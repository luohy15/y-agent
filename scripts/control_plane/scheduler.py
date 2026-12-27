"""In-process control-plane EC2 scheduler (todo 5093).

Declaratively mirrors the 20 existing worker/admin EventBridge schedules
(worker 13 + admin 7, excluding ``warm_api``), runs each due action in a thread
with per-action overlap protection, and logs every result or exception.

AWS EventBridge schedules are UTC; cron expressions use the six-field AWS form
(minute hour day-of-month month day-of-week year).
"""

import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from loguru import logger

from scripts.control_plane import load_worker_handler

_RATE_RE = re.compile(
    r"^rate\(\s*(\d+)\s+(minute|minutes|hour|hours|day|days)\s*\)$",
    re.IGNORECASE,
)
_CRON_RE = re.compile(r"^cron\(\s*(.+?)\s*\)$", re.IGNORECASE)
_RATE_UNIT_SECONDS = {
    "minute": 60,
    "minutes": 60,
    "hour": 3600,
    "hours": 3600,
    "day": 86400,
    "days": 86400,
}


@dataclass(frozen=True)
class ScheduledAction:
    action: str
    target: str
    schedule: str


SCHEDULED_ACTIONS = (
    # Worker schedules (14)
    ScheduledAction("recover_upload_jobs", "worker", "rate(5 minutes)"),
    ScheduledAction("recover_release_grants", "worker", "rate(2 minutes)"),
    ScheduledAction("fetch_rss_links", "worker", "rate(15 minutes)"),
    ScheduledAction("fetch_rss_xml", "worker", "rate(15 minutes)"),
    ScheduledAction("batch_download_links", "worker", "rate(3 minutes)"),
    ScheduledAction("generate_link_digest", "worker", "cron(30 0 * * ? *)"),
    ScheduledAction("sync_model_usage", "worker", "rate(5 minutes)"),
    ScheduledAction("rollup_api_latency", "worker", "rate(10 minutes)"),
    ScheduledAction("retention_maintenance", "worker", "cron(0 19 * * ? *)"),
    ScheduledAction("idle_stop_nodes", "worker", "rate(5 minutes)"),
    ScheduledAction("node_health_check", "worker", "rate(5 minutes)"),
    ScheduledAction("refresh_usage_limits", "worker", "rate(30 minutes)"),
    ScheduledAction("check_trace_liveness", "worker", "rate(5 minutes)"),
    ScheduledAction("deliver_chat_wakeups", "worker", "rate(1 minute)"),
    # Admin schedules (7; warm_api is replaced by the local /api/health check)
    ScheduledAction("init_db", "admin", "cron(0 6 * * ? *)"),
    ScheduledAction("check_reminders", "admin", "rate(1 minute)"),
    ScheduledAction("sync_model_context_window", "admin", "cron(20 18 * * ? *)"),
    ScheduledAction("todo_sla_digest", "admin", "cron(0 1 * * ? *)"),
    ScheduledAction("tick_routines", "admin", "rate(1 minute)"),
    ScheduledAction("tick_checkins", "admin", "rate(1 minute)"),
    ScheduledAction("retry_access_notifications", "admin", "rate(5 minutes)"),
)


def _parse_field(expr: str, min_value: int, max_value: int):
    expr = expr.strip()
    if expr in ("*", "?"):
        return ((min_value, max_value, 1),)
    tokens = []
    for part in expr.split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"invalid cron field: {expr!r}")
        if "/" in part:
            base, step_text = part.split("/", 1)
            step = int(step_text)
            if step <= 0:
                raise ValueError(f"invalid cron step: {expr!r}")
        else:
            base = part
            step = 1
        if base in ("*", "?"):
            low, high = min_value, max_value
        elif "-" in base:
            low_text, high_text = base.split("-", 1)
            low, high = int(low_text), int(high_text)
        else:
            low = high = int(base)
        if low < min_value or high > max_value or low > high:
            raise ValueError(f"cron value out of range: {expr!r}")
        tokens.append((low, high, step))
    return tuple(tokens)


def _field_matches(tokens, value: int) -> bool:
    return any(
        low <= value <= high and (value - low) % step == 0
        for low, high, step in tokens
    )


@dataclass(frozen=True)
class Schedule:
    kind: str
    interval_seconds: int | None = None
    cron_fields: tuple | None = None

    def next_after(self, after: datetime) -> datetime:
        if self.kind == "rate":
            assert self.interval_seconds is not None
            return after + timedelta(seconds=self.interval_seconds)
        assert self.cron_fields is not None
        return _next_cron_after(self.cron_fields, after)


def parse_schedule(expression: str) -> Schedule:
    rate_match = _RATE_RE.match(expression.strip())
    if rate_match:
        count = int(rate_match.group(1))
        unit = rate_match.group(2).lower()
        if count <= 0:
            raise ValueError(f"invalid rate schedule: {expression!r}")
        return Schedule(
            kind="rate",
            interval_seconds=count * _RATE_UNIT_SECONDS[unit],
        )
    cron_match = _CRON_RE.match(expression.strip())
    if not cron_match:
        raise ValueError(f"unsupported schedule expression: {expression!r}")
    parts = cron_match.group(1).split()
    if len(parts) != 6:
        raise ValueError(f"cron schedule must have 6 fields: {expression!r}")
    minute, hour, dom, month, dow, year = parts
    fields = (
        _parse_field(minute, 0, 59),
        _parse_field(hour, 0, 23),
        _parse_field(dom, 1, 31),
        _parse_field(month, 1, 12),
        _parse_field(dow, 1, 7),
        _parse_field(year, 1970, 2199),
    )
    return Schedule(kind="cron", cron_fields=fields)


def _date_matches(fields, day) -> bool:
    _, _, dom_tokens, month_tokens, dow_tokens, year_tokens = fields
    aws_dow = (day.isoweekday() % 7) + 1
    return (
        _field_matches(year_tokens, day.year)
        and _field_matches(month_tokens, day.month)
        and _field_matches(dom_tokens, day.day)
        and _field_matches(dow_tokens, aws_dow)
    )


def _next_cron_after(fields, after: datetime) -> datetime:
    day = after.date()
    for _ in range(366 * 5 + 1):
        if _date_matches(fields, day):
            minute_tokens, hour_tokens = fields[0], fields[1]
            for hour in range(24):
                if not _field_matches(hour_tokens, hour):
                    continue
                for minute in range(60):
                    if not _field_matches(minute_tokens, minute):
                        continue
                    candidate = datetime(
                        day.year,
                        day.month,
                        day.day,
                        hour,
                        minute,
                        tzinfo=timezone.utc,
                    )
                    if candidate > after:
                        return candidate
        day += timedelta(days=1)
    raise ValueError("cron expression has no match within 5 years")


def action_enabled(spec: ScheduledAction) -> bool:
    if spec.action == "idle_stop_nodes":
        value = (os.environ.get("IDLE_STOP_NODES_ENABLED") or "ENABLED").strip().upper()
        return value not in ("DISABLED", "FALSE", "0", "NO", "OFF")
    if spec.action == "node_health_check":
        value = (os.environ.get("NODE_HEALTH_CHECK_ENABLED") or "ENABLED").strip().upper()
        return value not in ("DISABLED", "FALSE", "0", "NO", "OFF")
    return True


def _run_action(spec: ScheduledAction):
    if spec.target == "worker":
        handler = load_worker_handler()
        return handler._handle_scheduled_action(spec.action, {"action": spec.action})
    if spec.target == "admin":
        from admin.handler import lambda_handler

        return lambda_handler({"action": spec.action}, None)
    raise ValueError(f"unknown scheduler target: {spec.target!r}")


_in_flight: set[str] = set()
_in_flight_lock = threading.Lock()


def _trigger(spec: ScheduledAction) -> None:
    with _in_flight_lock:
        if spec.action in _in_flight:
            logger.warning("[scheduler] skip overlapping action={}", spec.action)
            return
        _in_flight.add(spec.action)

    def _run():
        started = time.monotonic()
        try:
            result = _run_action(spec)
            elapsed_ms = int((time.monotonic() - started) * 1000)
            logger.info(
                "[scheduler] action={} target={} status=ok elapsed_ms={} result={}",
                spec.action,
                spec.target,
                elapsed_ms,
                str(result)[:500],
            )
        except Exception as exc:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            logger.exception(
                "[scheduler] action={} target={} status=error elapsed_ms={} error={}",
                spec.action,
                spec.target,
                elapsed_ms,
                type(exc).__name__,
            )
        finally:
            with _in_flight_lock:
                _in_flight.discard(spec.action)

    threading.Thread(
        target=_run,
        name=f"scheduler-{spec.action}",
        daemon=True,
    ).start()


@dataclass
class _ScheduleState:
    spec: ScheduledAction
    schedule: Schedule
    next_run: datetime


def _build_states(now: datetime) -> list[_ScheduleState]:
    states = []
    for spec in SCHEDULED_ACTIONS:
        schedule = parse_schedule(spec.schedule)
        states.append(
            _ScheduleState(
                spec=spec,
                schedule=schedule,
                next_run=schedule.next_after(now),
            )
        )
    return states


def main() -> None:
    now = datetime.now(timezone.utc)
    states = _build_states(now)
    logger.info("[scheduler] starting actions={} utc_now={}", len(states), now.isoformat())
    while True:
        now = datetime.now(timezone.utc)
        for state in states:
            if state.next_run > now:
                continue
            state.next_run = state.schedule.next_after(now)
            if not action_enabled(state.spec):
                logger.info(
                    "[scheduler] action={} skipped=disabled",
                    state.spec.action,
                )
                continue
            _trigger(state.spec)
        now = datetime.now(timezone.utc)
        nearest = min(state.next_run for state in states)
        delay = (nearest - now).total_seconds()
        time.sleep(max(0.05, min(delay, 1.0)))


if __name__ == "__main__":
    main()
