"""Shared CLI wording for an active todo's nearest outstanding wakeup (todo 3793).

The timestamp is display-only. It is not the todo due date, and it does not
say the trace is only waiting. Overdue means the receipt is past due and still
pending or accepted; the watchdog grace window is not applied here.
"""
from datetime import datetime, timezone
from typing import Optional

from yagent.time_util import _get_configured_tz


def wakeup_label(todo: dict, now_ms: Optional[int] = None) -> Optional[str]:
    if todo.get("status") != "active":
        return None
    ms = todo.get("next_wakeup_at_unix")
    if type(ms) is not int:
        return None
    if now_ms is None:
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    when = datetime.fromtimestamp(ms / 1000, tz=timezone.utc).astimezone(_get_configured_tz())
    stamp = when.strftime("%Y-%m-%d %H:%M")
    if ms < now_ms:
        return f"Wakeup overdue · {stamp}"
    return f"Wakeup scheduled · {stamp}"


def release_slot_label(todo: dict) -> Optional[str]:
    """Exact label for an active todo queued on a publication slot (todo 3797).

    Only the boolean True counts. Missing, null, and any other value hide the
    line. It does not change status and does not hide a wakeup.
    """
    if todo.get("status") != "active":
        return None
    if todo.get("has_pending_release_waiter") is not True:
        return None
    return "Waiting for release slot"


def _runtime_time(ms) -> Optional[str]:
    if type(ms) is not int:
        return None
    when = datetime.fromtimestamp(ms / 1000, tz=timezone.utc).astimezone(_get_configured_tz())
    return when.strftime("%H:%M")


def runtime_label(todo: dict, now_ms: Optional[int] = None) -> Optional[str]:
    """CLI wording for an active todo's runtime evidence (todo 5152).

    Mirrors the module runtime indicator: session, child, tmux, ended, wait,
    or unknown. Stale or malformed tmux/ended evidence reads as unknown; a
    missing or unrecognized runtime hides the line.
    """
    if todo.get("status") != "active":
        return None
    runtime = todo.get("runtime")
    if not isinstance(runtime, dict):
        return None
    state = runtime.get("state")
    if state == "session":
        return "Session running"
    if state == "child":
        return "Session ended · child session running"
    if state == "unknown":
        return "Session ended · job state unknown"
    if state == "wait":
        on = runtime.get("on")
        until = _runtime_time(runtime.get("until_unix"))
        if not isinstance(on, str) or not on or until is None:
            return None
        return f"Waiting on {on} · until {until}"
    if state not in ("tmux", "ended"):
        return None
    if now_ms is None:
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    observed = runtime.get("observed_at_unix")
    until = runtime.get("fresh_until_unix")
    if (type(observed) is not int or type(until) is not int
            or observed > now_ms or now_ms > until):
        return "Session ended · job state unknown"
    if state == "ended":
        return "Session ended"
    jobs = runtime.get("jobs")
    if not isinstance(jobs, list) or not jobs or not all(isinstance(j, str) and j for j in jobs):
        return "Session ended · job state unknown"
    seen = _runtime_time(observed)
    if seen is None:
        return "Session ended · job state unknown"
    return f"Session ended · tmux {', '.join(jobs)} running · seen {seen}"
