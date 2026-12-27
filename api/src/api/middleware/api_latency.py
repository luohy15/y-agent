"""Privacy-safe timing at the outer ASGI request boundary."""

from __future__ import annotations

import asyncio
import os
import queue
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Callable, Iterable

from loguru import logger
from starlette.routing import Match

from storage.service import api_latency as latency_service


MONITOR_SCOPE_KEY = "y_monitor"
UNMATCHED_ROUTE = "<unmatched>"
MAX_ROUTE_LENGTH = 512
ALLOWED_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"})
ALLOWED_STATUS_CLASSES = frozenset({"2xx", "3xx", "4xx", "5xx", "unk"})
ALLOWED_COMPLETIONS = frozenset(
    {"normal", "disconnect", "cancelled", "internal_failure"}
)
EXCLUDED_OPERATIONAL_PATHS = frozenset({
    "/api/health",
    "/docs",
    "/openapi.json",
    "/redoc",
})
# Long-lived server-push streams measure session lifetime, not API latency.
EXCLUDED_STREAMING_PATHS = frozenset({"/api/chat/messages"})
EXCLUDED_PATHS = EXCLUDED_OPERATIONAL_PATHS | EXCLUDED_STREAMING_PATHS
_FALSE_VALUES = frozenset({"0", "false", "off", "no"})
FREEZE_WATCHDOG_INTERVAL_SECONDS = 0.25
FREEZE_WATCHDOG_THRESHOLD_SECONDS = 1.0
_FREEZE_SPAN_RETENTION_SECONDS = 600.0
_WATCHDOG_INIT_LOCK = threading.Lock()
_watchdog: "FreezeWatchdog | None" = None
_CAPTURE_QUEUE_MAX = 1024
_CAPTURE_DROP_LOG_INTERVAL_SECONDS = 60.0
_capture_queue: "queue.Queue[dict] | None" = None
_capture_queue_lock = threading.Lock()
_capture_drop_lock = threading.Lock()
_capture_drop_count = 0
_capture_last_drop_log = 0.0


class FreezeWatchdog:
    """Detect process freeze/thaw gaps from ticks of a daemon thread.

    A gap between consecutive monotonic readings at least ``threshold_seconds``
    apart is recorded as a freeze span bracketed by those readings. Freeze
    spans are used only to discard capture attempts that may span a freeze.
    """

    def __init__(
        self,
        *,
        interval_seconds: float = FREEZE_WATCHDOG_INTERVAL_SECONDS,
        threshold_seconds: float = FREEZE_WATCHDOG_THRESHOLD_SECONDS,
    ):
        self._interval_seconds = interval_seconds
        self._threshold_seconds = threshold_seconds
        self._lock = threading.Lock()
        self._spans: deque[tuple[float, float]] = deque()
        self._last_tick = time.monotonic()
        self._started = False

    def ensure_started(self) -> None:
        if self._started:
            return
        with self._lock:
            if self._started:
                return
            self._started = True
            try:
                thread = threading.Thread(
                    target=self._run,
                    name="api-latency-freeze-watchdog",
                    daemon=True,
                )
                thread.start()
            except Exception:
                self._started = False
                raise

    def _run(self) -> None:
        while True:
            time.sleep(self._interval_seconds)
            try:
                now = time.monotonic()
                with self._lock:
                    self._advance_locked(now)
            except Exception:
                continue

    def _advance_locked(self, now: float) -> None:
        last = self._last_tick
        if now < last:
            self._last_tick = now
            return
        self._last_tick = now
        if now - last >= self._threshold_seconds:
            self._spans.append((last, now))
        cutoff = now - _FREEZE_SPAN_RETENTION_SECONDS
        while self._spans and self._spans[0][1] < cutoff:
            self._spans.popleft()

    def overlaps(self, started: float, ended: float) -> bool:
        """Return whether a detected freeze span intersects ``[started, ended]``."""
        now = time.monotonic()
        with self._lock:
            last = self._last_tick
            overlapped = any(
                started < span_end and ended > span_start
                for span_start, span_end in self._spans
            )
            if not overlapped and now - last >= self._threshold_seconds:
                # The watchdog thread may not have run since thaw yet. Only an
                # attempt that started before the gap is contaminated; a fresh
                # request whose start is already past the threshold began after
                # the freeze ended.
                if started - last < self._threshold_seconds:
                    overlapped = True
            self._advance_locked(now)
            return overlapped


def _get_watchdog() -> FreezeWatchdog:
    global _watchdog
    if _watchdog is None:
        with _WATCHDOG_INIT_LOCK:
            if _watchdog is None:
                _watchdog = FreezeWatchdog()
    return _watchdog


def _capture_writer(capture_queue: "queue.Queue[dict]") -> None:
    while True:
        payload = capture_queue.get()
        try:
            latency_service.capture(payload)
        except Exception as err:
            try:
                logger.warning(
                    "api latency capture failed completion={} error_type={}",
                    payload.get("completion"),
                    type(err).__name__,
                )
            except Exception:
                pass


def _ensure_capture_queue() -> "queue.Queue[dict]":
    global _capture_queue
    if _capture_queue is not None:
        return _capture_queue
    with _capture_queue_lock:
        if _capture_queue is None:
            capture_queue: "queue.Queue[dict]" = queue.Queue(maxsize=_CAPTURE_QUEUE_MAX)
            thread = threading.Thread(
                target=_capture_writer,
                args=(capture_queue,),
                name="api-latency-capture-writer",
                daemon=True,
            )
            thread.start()
            _capture_queue = capture_queue
    return _capture_queue


def _log_capture_drop() -> None:
    global _capture_drop_count, _capture_last_drop_log
    with _capture_drop_lock:
        _capture_drop_count += 1
        now = time.monotonic()
        if now - _capture_last_drop_log < _CAPTURE_DROP_LOG_INTERVAL_SECONDS:
            return
        dropped = _capture_drop_count
        _capture_drop_count = 0
        _capture_last_drop_log = now
    try:
        logger.warning(
            "api latency capture dropped reason=queue_full dropped={}",
            dropped,
        )
    except Exception:
        pass


def _enqueue_capture(payload: dict) -> None:
    capture_queue = _ensure_capture_queue()
    try:
        capture_queue.put_nowait(payload)
    except queue.Full:
        _log_capture_drop()


def normalize_method(value: object) -> str:
    method = str(value or "").upper()
    return method if method in ALLOWED_METHODS else "OTHER"


def normalize_status_class(value: object) -> str:
    try:
        status = int(value)
    except (TypeError, ValueError):
        return "unk"
    status_class = f"{status // 100}xx"
    return status_class if status_class in ALLOWED_STATUS_CLASSES else "unk"


def normalize_completion(value: object) -> str:
    completion = str(value or "")
    return completion if completion in ALLOWED_COMPLETIONS else "internal_failure"


def should_capture(scope: dict) -> bool:
    if os.getenv("Y_AGENT_MONITOR_CAPTURE", "1").lower() in _FALSE_VALUES:
        return False
    if scope.get("type") != "http" or str(scope.get("method") or "").upper() == "OPTIONS":
        return False
    path = scope.get("path") or ""
    root_path = scope.get("root_path") or ""
    full_path = root_path + path if root_path and not path.startswith(root_path) else path
    return full_path.startswith("/api/") and full_path not in EXCLUDED_PATHS


def _bounded_route(value: str) -> str:
    return value if len(value) <= MAX_ROUTE_LENGTH else UNMATCHED_ROUTE


def matched_route_template(scope: dict, routes: Iterable) -> str:
    """Return only a bounded framework-owned template, never the submitted path."""
    monitor = scope.get(MONITOR_SCOPE_KEY) or {}
    child_route = monitor.get("route")
    if child_route == UNMATCHED_ROUTE:
        return UNMATCHED_ROUTE
    if isinstance(child_route, str) and child_route.startswith("/"):
        slug = monitor.get("module_slug") or ""
        value = f"/api/module/{slug}{child_route}" if slug else child_route
        return _bounded_route(value)

    route = scope.get("route")
    template = getattr(route, "path", None)
    if template and template != "/api/module":
        root_path = scope.get("root_path") or ""
        if root_path and not template.startswith(root_path):
            template = root_path + template
        return _bounded_route(template) if template.startswith("/api/") else UNMATCHED_ROUTE

    for candidate in routes:
        try:
            match, _ = candidate.matches(scope)
        except Exception:
            continue
        candidate_path = getattr(candidate, "path", None)
        if (
            match == Match.FULL
            and candidate_path
            and candidate_path != "/api/module"
            and candidate_path.startswith("/api/")
        ):
            return _bounded_route(candidate_path)
    return UNMATCHED_ROUTE


class ApiLatencyMiddleware:
    """Record one fail-open event after an eligible response finishes.

    Duration is sampled immediately before the terminal body frame is handed
    to the outer send, and that sample is kept only when the handoff succeeds.
    Time spent inside the final send (adapter backpressure, or a Lambda freeze
    after the response is already complete) is not request latency. A failed
    or cancelled handoff discards the candidate and measures the unwind.
    """

    def __init__(
        self, app, routes: Callable[[], Iterable], module_slug: str = ""
    ):
        self.app = app
        self.routes = routes
        self.module_slug = module_slug

    async def __call__(self, scope, receive, send):
        if not should_capture(scope):
            await self.app(scope, receive, send)
            return

        started_at = datetime.now(timezone.utc)
        started = time.monotonic()
        try:
            watchdog = _get_watchdog()
            watchdog.ensure_started()
        except Exception:
            watchdog = None
        finished = None
        terminal_sampled = False
        terminal_gap_ms = None
        freeze_contaminated = False
        status = None
        disconnected = False
        completion = "normal"
        scope[MONITOR_SCOPE_KEY] = {"module_slug": self.module_slug}

        async def monitored_receive():
            nonlocal disconnected
            message = await receive()
            if message.get("type") == "http.disconnect":
                disconnected = True
            return message

        async def monitored_send(message):
            nonlocal disconnected, finished, status, terminal_sampled
            nonlocal terminal_gap_ms, freeze_contaminated
            if message.get("type") == "http.response.start":
                status = message.get("status")
            terminal = (
                message.get("type") == "http.response.body"
                and not message.get("more_body", False)
            )
            # Sample before the handoff. A freeze after the outer send has the
            # body, but before this coroutine resumes, must not extend duration.
            candidate = time.monotonic() if terminal else None
            if candidate is not None:
                terminal_sampled = True
                if watchdog is not None:
                    try:
                        freeze_contaminated = watchdog.overlaps(started, candidate)
                    except Exception:
                        freeze_contaminated = False
            try:
                await send(message)
            except OSError:
                disconnected = True
                raise
            finally:
                if candidate is not None:
                    terminal_gap_ms = max(0.0, (time.monotonic() - candidate) * 1000.0)
            if candidate is not None:
                finished = candidate

        try:
            await self.app(scope, monitored_receive, monitored_send)
            if disconnected:
                completion = "disconnect"
        except asyncio.CancelledError:
            completion = "disconnect" if disconnected else "cancelled"
            raise
        except Exception:
            completion = "disconnect" if disconnected else "internal_failure"
            if finished is None and not disconnected:
                status = 500
            raise
        finally:
            try:
                ended = finished if finished is not None else time.monotonic()
                duration_ms = max(0.0, (ended - started) * 1000.0)
                capture_lag_ms = max(0.0, (time.monotonic() - ended) * 1000.0)
                if freeze_contaminated:
                    try:
                        logger.warning(
                            "api latency capture dropped reason=freeze "
                            "duration_ms={} terminal_gap_ms={} capture_lag_ms={}",
                            duration_ms,
                            terminal_gap_ms,
                            capture_lag_ms,
                        )
                    except Exception:
                        pass
                else:
                    if duration_ms > 60_000 or capture_lag_ms > 60_000:
                        try:
                            logger.warning(
                                "api latency outlier terminal_sampled={} terminal_gap_ms={} "
                                "capture_lag_ms={} duration_ms={}",
                                terminal_sampled,
                                terminal_gap_ms,
                                capture_lag_ms,
                                duration_ms,
                            )
                        except Exception:
                            pass
                    monitor = scope.get(MONITOR_SCOPE_KEY) or {}
                    if completion == "normal" and finished is None:
                        completion = "disconnect" if disconnected else "internal_failure"
                    _enqueue_capture({
                        "started_at": started_at,
                        "duration_ms": duration_ms,
                        "method": normalize_method(scope.get("method")),
                        "route": matched_route_template(scope, self.routes()),
                        "status_class": normalize_status_class(status),
                        "completion": normalize_completion(completion),
                        "module_slug": monitor.get("module_slug") or "",
                    })
            except Exception as err:
                try:
                    logger.warning(
                        "api latency capture failed completion={} error_type={}",
                        completion,
                        type(err).__name__,
                    )
                except Exception:
                    pass
