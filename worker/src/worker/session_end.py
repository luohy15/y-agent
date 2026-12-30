"""Normal-session-end trace reconcile (todo 4077, todo 5205).

When a Claude Code turn closes out normally, the worker probes the owner's
default VM once, stores that snapshot like the scheduled refresher does, and
runs the same under-lock idle claim the trace-liveness watchdog uses. If
nothing else can advance the trace, the todo moves `active -> awaiting`
immediately instead of waiting for the next watchdog tick. The watchdog stays
the abnormal-recovery fallback; this path never completes a todo and never
writes progress.

A leader turn also gets a one-shot closeout guard (todo 5205): an active trace
that would be idle-claimed is left active and the leader chat gets one reminder
to close out or declare a hold; an awaiting trace with no gateway notification
recorded this turn gets one reminder to send it. Each state phase reminds at
most once, child chats never trigger it, and the reminder is a non-human
message that never auto-resumes the todo.

Every failure is logged and swallowed so the turn's closeout never depends on
it.
"""

from loguru import logger

from storage.repository.trace_runtime import upsert_snapshot
from storage.role import COORDINATOR_ROLE, effective_role
from storage.service import chat as chat_service
from storage.service import todo as todo_service
from storage.service.todo_history import changed_status
from storage.util import get_unix_timestamp
from worker.steps.check_trace_liveness import claim_idle_trace
from worker.steps.trace_runtime import probe_owner

ROOT_ROLE = "manager"
REASON = "session_end"
CLOSEOUT_GUARD_ACTION = "closeout_guard"


def _entry_field(entry, name):
    if isinstance(entry, dict):
        return entry.get(name)
    return getattr(entry, name, None)


def _guarded_this_phase(history, status: str) -> bool:
    entries = list(history or [])
    start = 0
    for index in range(len(entries) - 1, -1, -1):
        if changed_status(_entry_field(entries[index], "note")) == status:
            start = index
            break
    return any(
        _entry_field(entry, "action") == CLOSEOUT_GUARD_ACTION
        for entry in entries[start:]
    )


def _notified_this_turn(history, turn_started_ms) -> bool:
    if not turn_started_ms:
        return False
    for entry in history or []:
        if _entry_field(entry, "action") != "notified":
            continue
        timestamp = _entry_field(entry, "unix_timestamp")
        if isinstance(timestamp, int) and timestamp >= turn_started_ms:
            return True
    return False


def needs_closeout_guard(*, status: str, is_leader: bool, notified_this_turn: bool,
                         guarded_this_phase: bool) -> bool:
    """Whether a completed leader turn owes one closeout reminder for this phase."""
    if not is_leader or guarded_this_phase:
        return False
    if status == "active":
        return True
    if status == "awaiting":
        return not notified_this_turn
    return False


def _is_leader_chat(chat) -> bool:
    return effective_role(chat.role, chat.topic) == COORDINATOR_ROLE


def _guard_message(todo_id: str, chat_id: str, status: str) -> str:
    if status == "active":
        return (
            f"[closeout-guard] Todo {todo_id} is still active with no live session. "
            f"Close it out with `y todo closeout {todo_id} --note \"...\" -m \"...\"`, "
            "or declare the remaining dependency with `y todo hold` / hand it off."
        )
    return (
        f"[closeout-guard] Todo {todo_id} is awaiting but no gateway notification "
        "was recorded this turn. Send the user-visible notice with "
        f"`y gateway send -m \"...\" --todo-id {todo_id} --chat-id {chat_id}`."
    )


async def _apply_closeout_guard(user_id: int, chat, todo, status: str) -> None:
    todo_service.append_history(
        user_id, todo.todo_id, action=CLOSEOUT_GUARD_ACTION, note=f"phase={status}",
    )
    await chat_service.deliver_user_message(
        user_id, chat, _guard_message(todo.todo_id, chat.id, status),
        human_reply=False, source=CLOSEOUT_GUARD_ACTION,
    )


def should_reconcile(chat) -> bool:
    """Only a persisted, non-root trace belongs to a session-end reconcile.

    Root chats carry queue traces, not a trace this turn owns; a chat without a
    persisted trace has nothing to reconcile.
    """
    return bool((chat.trace_id or "").strip()) and chat.role != ROOT_ROLE


async def reconcile_session_end(user_id: int, chat, turn_started_at=None) -> dict:
    """Reconcile one normally completed turn's trace. Never raises."""
    trace_id = (chat.trace_id or "").strip()
    if not should_reconcile(chat):
        return {"status": "skip", "reason": "root role" if trace_id else "no trace"}

    todo = todo_service.get_todo(user_id, trace_id)
    if todo is None:
        return {"status": "skip", "reason": "no todo"}
    turn_started_ms = int(turn_started_at * 1000) if turn_started_at else None
    is_leader = _is_leader_chat(chat)
    if todo.status == "awaiting":
        if not needs_closeout_guard(
            status="awaiting", is_leader=is_leader,
            notified_this_turn=_notified_this_turn(todo.history, turn_started_ms),
            guarded_this_phase=_guarded_this_phase(todo.history, "awaiting"),
        ):
            return {"status": "skip", "reason": "awaiting guard not needed"}
        try:
            await _apply_closeout_guard(user_id, chat, todo, "awaiting")
        except Exception:
            logger.exception("session_end: awaiting guard failed: user_id={}", user_id)
            return {"status": "failed"}
        return {"status": "guard", "phase": "awaiting"}
    if todo.status != "active":
        # An explicit awaiting by the session (or any other non-active state)
        # wins; it already wrote the awaiting state and history.
        return {"status": "skip", "reason": "not active"}

    guard_needed = needs_closeout_guard(
        status="active", is_leader=is_leader, notified_this_turn=False,
        guarded_this_phase=_guarded_this_phase(todo.history, "active"),
    )
    try:
        result = await _reconcile_active(user_id, todo, guard_needed)
    except Exception:
        logger.exception("session_end: reconcile failed: user_id={}", user_id)
        return {"status": "failed"}
    if result.get("evidence") == "closeout_guard":
        try:
            await _apply_closeout_guard(user_id, chat, todo, "active")
        except Exception:
            logger.exception("session_end: active guard failed: user_id={}", user_id)
            return {"status": "failed", "outcome": result.get("outcome")}
        return {
            "status": "guard",
            "phase": "active",
            "outcome": result.get("outcome"),
            "runtime_state": result.get("runtime_state"),
        }
    return result


async def _reconcile_active(user_id: int, todo, guard_needed: bool = False) -> dict:
    # Probe time T bounds every claim: only evidence observed at or after it
    # can prove this turn's trace ended.
    observed_at = get_unix_timestamp()
    jobs = await probe_owner(user_id)
    try:
        upsert_snapshot(user_id, observed_at, ok=jobs is not None, jobs=jobs or {})
    except Exception:
        logger.exception("session_end: snapshot write failed: user_id={}", user_id)

    guard = (lambda session, row: True) if guard_needed else None
    result = claim_idle_trace(user_id, todo, REASON, observed_at, guard=guard)
    return {
        "status": "ok",
        "outcome": result["outcome"],
        "evidence": result["evidence"],
        "runtime_state": result["runtime_state"],
    }
