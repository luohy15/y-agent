"""Todo service."""

from datetime import datetime, timezone
from typing import List, Optional, Tuple
from loguru import logger
from sqlalchemy.exc import IntegrityError
from storage.entity.dto import Todo, TodoHistoryEntry
from storage.database.base import get_db
from storage.repository import chat as chat_repo
from storage.repository import chat_wakeup as wakeup_repo
from storage.repository import dev_release as release_repo
from storage.repository import todo as todo_repo
from storage.repository import trace_runtime as runtime_repo
from storage.repository import entity_tag as tag_repo
from storage.service import gateway as gateway_service
from storage.service import user_preference as user_pref_service
from storage.service.todo_history import changed_progress
from storage.service.todo_notice import (
    FAULT_TEXT_LIMIT,
    fault_sentence,
    notice_heading,
    validate_notice,
    validate_result,
)
from storage.service.user_preference import DEFAULT_LANGUAGE
from storage.service.trace_runtime import derive_runtime, machine_wait_live
from storage.util import generate_id, get_utc_iso8601_timestamp, get_unix_timestamp, local_today
from storage.todo_sla import OPEN_STATUSES, resolve_sla, is_overdue, format_digest


def list_todos(
    user_id: int,
    status: Optional[str] = None,
    priority: Optional[str] = None,
    query: Optional[str] = None,
    unread: Optional[bool] = None,
    tag: Optional[str] = None,
    on: Optional[str] = None,
    from_: Optional[str] = None,
    to: Optional[str] = None,
    created_on: Optional[str] = None,
    created_from: Optional[str] = None,
    created_to: Optional[str] = None,
    updated_on: Optional[str] = None,
    updated_from: Optional[str] = None,
    updated_to: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    include_history: bool = True,
    sort: Optional[str] = None,
    order: str = "desc",
    open: Optional[bool] = None,
    overdue: Optional[bool] = None,
) -> List[Todo]:
    """Preserve the repository's list result and optional internal trace flags."""
    return todo_repo.list_todos(
        user_id,
        status=status,
        priority=priority,
        query=query,
        unread=unread,
        tag=tag,
        on=on,
        from_=from_,
        to=to,
        created_on=created_on,
        created_from=created_from,
        created_to=created_to,
        updated_on=updated_on,
        updated_from=updated_from,
        updated_to=updated_to,
        limit=limit,
        offset=offset,
        include_history=include_history,
        sort=sort,
        order=order,
        open=open,
        overdue=overdue,
    )


def get_todo(user_id: int, todo_id: str) -> Optional[Todo]:
    return todo_repo.get_todo(user_id, todo_id)


def attach_next_wakeup(user_id: int, todos: List[Todo]) -> None:
    """Set `next_wakeup_at_unix` for display. Active rows get the earliest
    outstanding same-owner receipt; every other status gets None.

    This does not write the todo. A running chat does not hide the receipt,
    and the value is not proof that the trace is only waiting.
    """
    active_ids = [todo.todo_id for todo in todos if todo.status == "active" and todo.todo_id]
    due = wakeup_repo.next_wakeup_at_by_trace(user_id, active_ids) if active_ids else {}
    for todo in todos:
        todo.next_wakeup_at_unix = due.get(todo.todo_id) if todo.status == "active" else None


def attach_pending_release_waiter(user_id: int, todos: List[Todo]) -> None:
    """Set `has_pending_release_waiter` for display.

    Active rows are true when this owner has a pending publication waiter on
    that trace. Every other status is false. This does not write the todo or
    the receipt. A running chat does not hide the waiter, and the flag is not
    proof that the trace is only waiting or that publication is authorized.
    """
    active_ids = [todo.todo_id for todo in todos if todo.status == "active" and todo.todo_id]
    pending = release_repo.pending_release_traces(user_id, active_ids) if active_ids else set()
    for todo in todos:
        todo.has_pending_release_waiter = (
            todo.todo_id in pending if todo.status == "active" else False
        )


def attach_runtime_evidence(user_id: int, todos: List[Todo], now_ms: Optional[int] = None) -> None:
    """Set `runtime` for display on active rows (todo 4070).

    One roles read plus one snapshot read per request, none when there is no
    active row. The payload explains who is still working (session, child,
    tmux job, unknown, or ended); it never changes status and is never proof
    that a trace is only waiting. Every other status gets None.
    """
    active = [todo for todo in todos if todo.status == "active" and todo.todo_id]
    if not active:
        for todo in todos:
            todo.runtime = None
        return
    now_ms = now_ms if now_ms is not None else get_unix_timestamp()
    trace_ids = {todo.todo_id for todo in active}
    with get_db() as session:
        roles = runtime_repo.trace_runtime_roles(session, {user_id}, trace_ids)
        snapshot = runtime_repo.get_snapshots(session, {user_id}).get(user_id)
    for todo in todos:
        todo.runtime = (
            derive_runtime(roles.get((user_id, todo.todo_id)), snapshot, todo.todo_id, now_ms,
                           machine_wait=todo.machine_wait)
            if todo.status == "active" and todo.todo_id else None
        )


def attach_language(user_id: int, todos: List[Todo]) -> None:
    """Set `effective_language` / `language_source` for display (todo 4687).

    One account read per request; each row's stored task language is already on
    the DTO, so no per-todo query is needed. This does not write the todo.
    """
    account = user_pref_service.get_language(user_id)
    for todo in todos:
        description = user_pref_service.describe_language(
            user_id, todo.language, account_language=account,
        )
        todo.effective_language = description.language
        todo.language_source = description.source


def find_todos_by_ids(user_id: int, todo_ids: List[str]) -> dict:
    """Return {todo_id: Todo} for owner-scoped tag hydration."""
    return todo_repo.find_todos_by_ids(user_id, todo_ids)


_GLOBAL_ID_ATTEMPTS = 5


def _is_global_id_conflict(exc: IntegrityError) -> bool:
    """True only for a collision on todo.global_id, never another constraint."""
    orig = getattr(exc, "orig", None)
    diag = getattr(orig, "diag", None)
    constraint = getattr(diag, "constraint_name", None) if diag is not None else None
    return constraint == "uq_todo_global_id" or "uq_todo_global_id" in str(orig or exc)


def _auto_route_tag_for(user_id: int, tags, priority: Optional[str]) -> Optional[str]:
    """Best-effort auto routing tag; a failed check must never block a todo write."""
    try:
        from storage.service import bot_resolution
        return bot_resolution.auto_routing_tag(user_id, tags, priority)
    except Exception as exc:
        logger.warning(
            "todo auto routing tag skipped for user {}: {}: {}",
            user_id, type(exc).__name__, exc,
        )
        return None


def _transition_with_auto_tag(session, row, fields, auto_tag: Optional[str] = None) -> bool:
    if not auto_tag:
        return _transition_locked(session, row, fields)
    try:
        return _transition_locked(session, row, fields, auto_tag=auto_tag)
    except tag_repo.UnknownTagError as exc:
        logger.warning(
            "todo auto routing tag {} rejected for user {} todo {}: {}; applying without it",
            auto_tag, row.user_id, row.todo_id, exc,
        )
        fallback_fields = {key: value for key, value in fields.items() if key != "tags"}
        return _transition_locked(session, row, fallback_fields)


def create_todo(
    user_id: int,
    name: str,
    desc: Optional[str] = None,
    tags: Optional[List[str]] = None,
    due_date: Optional[str] = None,
    priority: Optional[str] = None,
    sla: Optional[str] = None,
    pinned: bool = False,
    language: Optional[str] = None,
) -> Todo:
    if pinned and sla is not None:
        raise ValueError("A pinned long-term goal takes no SLA")
    task_language = user_pref_service.normalize_task_language(language)
    sla_due_at = None if pinned else resolve_sla(sla, priority, local_today())
    # Find smallest available positive integer ID for this user
    existing_ids = todo_repo.get_all_todo_ids(user_id)
    used = set()
    for tid in existing_ids:
        try:
            used.add(int(tid))
        except (ValueError, TypeError):
            pass
    next_id = 1
    while next_id in used:
        next_id += 1

    auto_tag = _auto_route_tag_for(user_id, tags, priority)
    created_at = get_utc_iso8601_timestamp()
    created_unix = get_unix_timestamp()

    def make_todo(auto_route_tag: Optional[str]) -> Todo:
        todo_tags = tags
        note = f"pinned={pinned!r}, sla_due_at={sla_due_at!r}"
        if auto_route_tag:
            todo_tags = [*tag_repo.normalize_tags(tags), auto_route_tag]
            note = f"{note}, auto_route_tag={auto_route_tag}"
        return Todo(
            todo_id=str(next_id),
            name=name,
            global_id=generate_id(),
            desc=desc,
            tags=todo_tags,
            due_date=due_date,
            priority=priority,
            language=task_language,
            status="pending",
            pinned=pinned,
            sla_due_at=sla_due_at,
            history=[TodoHistoryEntry(
                timestamp=created_at, unix_timestamp=created_unix, action="created", note=note,
            )],
        )

    last_error: Optional[IntegrityError] = None
    for _ in range(_GLOBAL_ID_ATTEMPTS):
        todo = make_todo(auto_tag)
        try:
            return todo_repo.save_todo(user_id, todo)
        except tag_repo.UnknownTagError as exc:
            if not auto_tag:
                raise
            logger.warning(
                "create_todo: auto routing tag {} rejected for user {}: {}; creating without it",
                auto_tag, user_id, exc,
            )
            auto_tag = None
            try:
                return todo_repo.save_todo(user_id, make_todo(None))
            except IntegrityError as inner_exc:
                if not _is_global_id_conflict(inner_exc):
                    raise
                last_error = inner_exc
        except IntegrityError as exc:
            if not _is_global_id_conflict(exc):
                raise
            last_error = exc
    raise last_error


def _changed_progress_value(note: str) -> Optional[str]:
    """Extract the new `progress` value from an `update_todo` history note."""
    return changed_progress(note)


def get_latest_marker(todo: Todo, marker: str) -> Optional[str]:
    """Return the most recent history entry whose new progress value starts with `marker`,
    formatted as "<timestamp> <note>", or None. Used to surface a single compact status
    line (e.g. the dev coordinator's `[dev-claim]` lock marker) without exposing full
    history via the CLI.

    Matches only entries where `marker` is the actual prefix of the progress text that was
    written, not an incidental mention elsewhere in a note's prose (e.g. a progress update
    that happens to reference "[dev-claim]" mid-sentence must not be mistaken for a real
    marker entry).
    """
    for entry in reversed(todo.history or []):
        if not entry.note:
            continue
        progress_value = _changed_progress_value(entry.note)
        if progress_value is not None and progress_value.startswith(marker):
            return f"{entry.timestamp} {entry.note}"
    return None


STATUS_ACTION = {
    "pending": "deactivated", "active": "activated",
    "awaiting": "awaiting", "completed": "completed", "deleted": "deleted",
}
UNPIN_STATUSES = {"completed", "deleted"}
LEGACY_AWAITING_FIELDS = {"awaiting", "awaiting_until"}
_RESUME_GUIDANCE = {
    "pending": "Cannot auto-resume an unstarted task; use status=active",
    "completed": "Cannot auto-resume closed work; use status=active or status=awaiting",
    "deleted": "Cannot auto-resume closed work; use status=active or status=awaiting",
}


def _legacy_awaiting_rejected(fields) -> None:
    if fields.keys() & LEGACY_AWAITING_FIELDS:
        raise ValueError(
            "awaiting and awaiting_until are no longer writable; "
            "use y todo status <id> awaiting/active or status=awaiting"
        )


def _pointer_chat(session, row, chat_id: str, field: str = "handle_chat") -> None:
    from storage.entity.chat import ChatEntity
    if not session.query(ChatEntity.id).filter_by(
        user_id=row.user_id, chat_id=chat_id, trace_id=row.todo_id,
    ).first():
        raise ValueError(f"{field} must name a same-owner, same-todo chat")


def _status_side_effects(row, fields, status: str) -> None:
    if status in {"completed", "deleted"}:
        fields["handle_chat"] = None
    if fields.get("status") == row.status:
        return
    fields["machine_wait"] = None
    fields["completed_at"] = get_utc_iso8601_timestamp() if status == "completed" else None
    if row.pinned and "pinned" not in fields and status in UNPIN_STATUSES:
        fields["pinned"] = False


def _transition_locked(session, row, fields, *, action="updated", extra_note=None, notice=None,
                       auto_tag=None):
    """Owner-locked status/pointer transition. Returns whether the row changed.

    `extra_note` is bounded fault evidence (watchdog/death claims only) folded
    into the same history entry as the status change, never a separate reason
    field or a synthetic agent progress message. `notice` is a writer-supplied
    awaiting summary, labelled separately so the DM's content is auditable.
    `auto_tag` records the server-side routing tag added on this transition.
    """
    fields = dict(fields)
    _legacy_awaiting_rejected(fields)
    if "status" in fields:
        status = fields["status"]
        if status not in STATUS_ACTION:
            raise ValueError("Invalid todo status")
        if status == "awaiting" and notice and row.status == "awaiting":
            raise ValueError(
                "notice is only sent when a todo newly enters awaiting; "
                "no new notice was sent. Resume to active, then await with --note"
            )
        _status_side_effects(row, fields, status)
    if "handle_chat" in fields:
        if "status" not in fields and row.status in {"completed", "deleted"}:
            raise ValueError("handle_chat is not writable on closed work")
        if fields.get("handle_chat"):
            _pointer_chat(session, row, fields["handle_chat"], "handle_chat")
    if "tags" in fields:
        fields["tags"] = tag_repo.require_known_tags(session, row.user_id, fields["tags"])
        tag_repo.sync_tags_locked(session, row.user_id, "todo", row.todo_id, fields["tags"])
    changed = {k: v for k, v in fields.items() if getattr(row, k) != v}
    if not changed:
        return False
    if "status" in changed:
        action = STATUS_ACTION.get(fields["status"], action)
        if row.status == "awaiting" and fields["status"] == "active":
            action = "resumed"
    for key, value in changed.items():
        setattr(row, key, value)
    note = f"changed: {', '.join(f'{k}={v!r}' for k, v in changed.items())}"
    if auto_tag:
        note = f"{note}; auto_route_tag={auto_tag}"
    if extra_note:
        note = f"{note}; fault: {extra_note[:FAULT_TEXT_LIMIT]}"
    if notice and "status" in changed:
        note = f"{note}; notice: {notice}"
    row.history = [*(row.history or []), TodoHistoryEntry(
        timestamp=get_utc_iso8601_timestamp(), unix_timestamp=get_unix_timestamp(),
        action=action, note=note,
    ).to_dict()]
    return True


def awaiting_notice_text(todo: Todo, extra: Optional[str] = None,
                         language: str = DEFAULT_LANGUAGE) -> str:
    """Plain-text owner DM for a new awaiting inbox entry.

    The heading carries only the todo id; the stored name is not rendered.
    `extra` is bounded context from the triggering event: a writer-supplied
    summary, or a watchdog/death claim's localized sentence plus an optional
    raw error tail. It is never read back from a persisted reason field. The
    heading follows the recipient's language; `extra` is already in that
    language when a fault catalog produced it.
    """
    lines = [notice_heading(todo.todo_id, language)]
    if extra:
        lines.append(extra[:FAULT_TEXT_LIMIT])
    return "\n".join(lines)


def _maybe_notice(user_id: int, todo_id: str, todo: Optional[Todo], entered: bool,
                  *, extra: Optional[str] = None,
                  language: Optional[str] = None) -> Optional[Todo]:
    if todo and entered:
        try:
            # The mutated row's own task language wins, else the owner's account
            # preference (todo 4687); the notice follows the task it is about.
            lang = language or user_pref_service.resolve_language(user_id, todo.language)
            result = gateway_service.send(
                user_id, awaiting_notice_text(todo, extra, lang), message_type="todo_awaiting",
            )
            if not result.ok:
                logger.warning(
                    "todo awaiting notice undelivered: user_id={} todo_id={} channel={} preference={}",
                    user_id, todo_id, result.channel, result.preference,
                )
        except Exception:
            logger.exception(
                "todo awaiting notice failed: user_id={} todo_id={}", user_id, todo_id,
            )
    return todo


def _mutate_transition(user_id: int, todo_id: str, mutate, *, lock_tags: bool = False) -> Tuple[Optional[Todo], bool, bool]:
    entered = False
    changed = False

    def apply(session, row):
        nonlocal entered, changed
        before = row.status
        changed = bool(mutate(session, row))
        entered = changed and before != "awaiting" and row.status == "awaiting"
        return changed

    return todo_repo.mutate_todo(user_id, todo_id, apply, lock_tags=lock_tags), entered, changed


def update_todo(user_id: int, todo_id: str, **fields) -> Optional[Todo]:
    allowed = {"name", "desc", "tags", "due_date", "priority", "progress", "status", "language"}
    unknown = fields.keys() - allowed - LEGACY_AWAITING_FIELDS
    if unknown:
        raise ValueError("Unknown todo fields")
    _legacy_awaiting_rejected(fields)
    if "language" in fields:
        # `default` / empty clears it back to inheriting the account preference.
        fields["language"] = user_pref_service.normalize_task_language(fields["language"])

    def apply(session, row):
        transition_fields = dict(fields)
        auto_tag = None
        if (
            transition_fields.get("status") == "active"
            and row.status != "active"
            and "tags" not in transition_fields
        ):
            auto_tag = _auto_route_tag_for(
                user_id, row.tags, transition_fields.get("priority", row.priority),
            )
            if auto_tag:
                transition_fields["tags"] = [*(row.tags or []), auto_tag]
        return _transition_with_auto_tag(session, row, transition_fields, auto_tag)

    lock_tags = "tags" in fields or fields.get("status") == "active"
    todo, entered, _changed = _mutate_transition(user_id, todo_id, apply, lock_tags=lock_tags)
    return _maybe_notice(user_id, todo_id, todo, entered)


def find_handle_state(user_id: int, todo_id: str) -> Tuple[Optional[str], Optional[str]]:
    return todo_repo.find_handle_state(user_id, todo_id)


def set_handle(user_id: int, todo_id: str, chat_id: str) -> Optional[Todo]:
    if not isinstance(chat_id, str) or not chat_id.strip():
        raise ValueError("chat_id is required")
    return todo_repo.mutate_todo(user_id, todo_id, lambda session, row: _transition_locked(
        session, row, {"handle_chat": chat_id}))


def set_machine_wait(user_id: int, todo_id: str, on: str, chat_id: str,
                     until: Optional[int] = None) -> Optional[Todo]:
    if not isinstance(on, str) or not on.strip() or len(on) > 120:
        raise ValueError("on must be non-empty and at most 120 characters")
    if not isinstance(chat_id, str) or not chat_id.strip():
        raise ValueError("chat_id is required")

    def apply(session, row):
        from storage.entity.chat import ChatEntity

        if row.status != "active":
            raise ValueError("machine wait requires an active todo")
        now = get_unix_timestamp()
        deadline = now + 6 * 60 * 60 * 1000 if until is None else until
        if type(deadline) is not int or not now < deadline <= now + 24 * 60 * 60 * 1000:
            raise ValueError("until must be in the future and at most 24 hours away")
        if not session.query(ChatEntity.id).filter_by(
            user_id=row.user_id, chat_id=chat_id, trace_id=row.todo_id,
        ).first():
            raise ValueError("chat_id must name a same-owner, same-todo chat")
        return _transition_locked(session, row, {"machine_wait": {
            "on": on.strip(), "chat_id": chat_id, "since": now, "until": deadline,
        }}, action="waiting")

    return todo_repo.mutate_todo(user_id, todo_id, apply)


def clear_machine_wait_locked(session, row) -> bool:
    return _transition_locked(session, row, {"machine_wait": None}, action="wait cleared")


def clear_machine_wait(user_id: int, todo_id: str) -> Optional[Todo]:
    return todo_repo.mutate_todo(user_id, todo_id, clear_machine_wait_locked)


def pin_todo(user_id: int, todo_id: str, pinned: bool, sla: Optional[str] = None) -> Optional[Todo]:
    if pinned and sla is not None:
        raise ValueError("A pinned long-term goal takes no SLA")

    def apply(session, row):
        if row.status not in OPEN_STATUSES:
            raise ValueError("Pin/unpin requires an open todo")
        if bool(row.pinned) == pinned:
            if sla is not None:
                raise ValueError("Todo is already unpinned; use renew to change its SLA")
            return False
        due = None if pinned else resolve_sla(sla, row.priority, local_today())
        return _transition_locked(session, row, {"pinned": pinned, "sla_due_at": due},
                                  action="pinned" if pinned else "unpinned")

    return todo_repo.mutate_todo(user_id, todo_id, apply)


def renew_todo(user_id: int, todo_id: str, sla: Optional[str] = None) -> Optional[Todo]:
    def apply(session, row):
        if row.pinned or row.status not in OPEN_STATUSES:
            raise ValueError("Renew requires an open, non-pinned todo; unpin a long-term goal first")
        due = resolve_sla(sla, row.priority, local_today())
        changed = _transition_locked(session, row, {"sla_due_at": due}, action="sla renewed")
        if not changed:
            row.history = [*(row.history or []), TodoHistoryEntry(
                timestamp=get_utc_iso8601_timestamp(), unix_timestamp=get_unix_timestamp(),
                action="sla renewed", note=f"sla_due_at={due!r}",
            ).to_dict()]

    return todo_repo.mutate_todo(user_id, todo_id, apply)


def _stale_handle_rows(rows: list, states: dict) -> list:
    """Rows whose handle names a chat that can no longer answer.

    ``states`` maps chat_id to ``(status, needs_attention)`` and omits chats
    that no longer exist. Awaiting rows are never stale: entering awaiting is
    itself the pointer write, so that chat owns the conversation by design.
    """
    stale = []
    for row in rows:
        handle = row.get("handle_chat")
        if not handle or row["status"] == "awaiting":
            continue
        state = states.get(handle)
        if state is None:
            stale.append({**row, "chat_status": None})
            continue
        status, needs_attention = state
        if status != "running" and not needs_attention:
            stale.append({**row, "chat_status": status})
    return stale


def audit_todos(user_id: int) -> dict:
    today = local_today()
    todos = todo_repo.list_open_todos(user_id)
    rows = [todo.to_dict() for todo in todos]
    rank = {"high": 0, "medium": 1, "low": 2}
    rows.sort(key=lambda t: (t["sla_due_at"] or "9999-12-31",
                            rank.get(t.get("priority"), 3), len(t["todo_id"]), t["todo_id"]))
    overdue = [t for t in rows if is_overdue(t["sla_due_at"], t["pinned"], t["status"], today)]
    handles = {t["handle_chat"] for t in rows if t["handle_chat"]}
    return {
        "today": today.isoformat(), "total": len(rows),
        "status_counts": {status: sum(t["status"] == status for t in rows) for status in OPEN_STATUSES},
        "priority_counts": {priority: sum((t.get("priority") or "none") == priority for t in rows)
                            for priority in ("high", "medium", "low", "none")},
        "overdue_count": len(overdue), "overdue": overdue,
        "due_today": [t for t in rows if not t["pinned"] and t["sla_due_at"] == today.isoformat()],
        "oldest": sorted((t for t in rows if not t["pinned"]),
                         key=lambda t: (t.get("created_at_unix") or 0, t["todo_id"]))[:10],
        "pinned": [t for t in rows if t["pinned"]],
        "stale_handles": _stale_handle_rows(rows, chat_repo.find_chat_states(user_id, list(handles))),
    }


def notify_sla_digest(user_id: int) -> bool:
    text = format_digest(audit_todos(user_id), user_pref_service.get_language(user_id))
    return bool(gateway_service.send(user_id, text, message_type="todo_sla_digest")) if text else False


def _append_progress_result(progress: Optional[str], result: str) -> str:
    """Append the closing result as the last `Result:` line of `progress`."""
    line = f"Result: {result}"
    existing = (progress or "").rstrip()
    return f"{existing}\n{line}" if existing else line


def update_status(
    user_id: int, todo_id: str, status: str, chat_id: Optional[str] = None,
    notice: Optional[str] = None, result: Optional[str] = None,
) -> Optional[Todo]:
    if status not in STATUS_ACTION:
        raise ValueError("Invalid todo status")
    if chat_id is not None and status != "awaiting":
        raise ValueError("chat_id is only valid when status is awaiting")
    if notice is not None and status != "awaiting":
        raise ValueError("notice is only valid when status is awaiting")
    if result is not None and status != "completed":
        raise ValueError("result is only valid when status is completed")
    summary = validate_notice(notice)
    closing = validate_result(result)

    def apply(session, row):
        if status == "awaiting":
            return _await_locked(session, row, chat_id, notice=summary)
        fields = {"status": status}
        if closing:
            fields["progress"] = _append_progress_result(row.progress, closing)
        auto_tag = None
        if status == "active" and row.status != "active":
            auto_tag = _auto_route_tag_for(user_id, row.tags, row.priority)
            if auto_tag:
                fields["tags"] = [*(row.tags or []), auto_tag]
        return _transition_with_auto_tag(session, row, fields, auto_tag)

    todo, entered, _changed = _mutate_transition(
        user_id, todo_id, apply, lock_tags=status == "active",
    )
    return _maybe_notice(user_id, todo_id, todo, entered, extra=summary)


def _await_locked(
    session, row, chat_id: Optional[str], *, extra_note: Optional[str] = None,
    notice: Optional[str] = None,
) -> bool:
    fields = {"status": "awaiting"}
    if chat_id is not None:
        fields["handle_chat"] = chat_id
    return _transition_locked(
        session, row, fields, extra_note=extra_note, notice=notice,
    )


def resume_locked(session, row) -> bool:
    """Owner-locked awaiting-to-active helper for human-message auto-resume.

    Explicit status writes use `update_status` / `_transition_locked` and allow
    every source-to-target pair. Automatic resume stays awaiting-only so a
    human message cannot revive pending or closed work.
    """
    if row.status == "active":
        return False
    if row.status != "awaiting":
        raise ValueError(_RESUME_GUIDANCE.get(row.status, "Auto-resume requires an awaiting todo"))
    return _transition_locked(session, row, {"status": "active"})


def claim_fault(user_id: int, todo_id: str, *, expected_updated_at_unix: int, recheck,
                language: Optional[str] = None) -> Tuple[Optional[Todo], bool]:
    """Watchdog/death fault claim: active -> awaiting under fresh under-lock evidence.

    `recheck(session, row)` re-validates the fault against the locked row and
    returns `(detail_text, pointer_chat_id, user_blocked)` to claim with, or `None` to abort
    without mutation. `detail_text` is bounded fault evidence folded into the
    same history entry as the status change and into the owner notice; it is
    never read back from a persisted reason field. Only an `active` row with
    the expected `updated_at_unix` is eligible, so intervening progress/status
    writes invalidate a stale claim attempt before `recheck` even runs.
    `language` lets the caller resolve the trace's effective language once
    outside the lock (its fault sentences already use that language); omitted,
    this trace's task language or the owner's preference is read here.
    """
    language = language or user_pref_service.resolve_trace_language(user_id, todo_id)
    claimed = {}

    def apply(session, row):
        if row.status != "active" or row.updated_at_unix != expected_updated_at_unix:
            return False
        wait = row.machine_wait
        outcome = recheck(session, row)
        if outcome is None:
            return False
        detail, pointer_chat_id, user_blocked = outcome
        if machine_wait_live(wait, get_unix_timestamp()) and not user_blocked:
            return False
        if wait and not user_blocked:
            lapsed = datetime.fromtimestamp(wait["until"] / 1000, tz=timezone.utc).isoformat()
            detail = fault_sentence("lapsed_wait", language, on=wait["on"], until=lapsed)
        claimed["detail"] = detail
        return _await_locked(session, row, pointer_chat_id, extra_note=detail)

    todo, entered, changed = _mutate_transition(user_id, todo_id, apply)
    return _maybe_notice(
        user_id, todo_id, todo, entered, extra=claimed.get("detail"), language=language,
    ), changed


def bulk_update_todos(
    user_id: int,
    todo_ids: List[str],
    *,
    status: Optional[str] = None,
    priority: Optional[str] = None,
    pinned: Optional[bool] = None,
) -> int:
    """Apply one or more updates to a batch of todos, reusing the single-todo
    service functions so each keeps its own history semantics. Missing todo_ids
    are silently skipped. Returns the count of todos that were updated."""
    count = 0
    for todo_id in todo_ids:
        updated = False
        if status is not None:
            if update_status(user_id, todo_id, status) is not None:
                updated = True
        if priority is not None:
            if update_todo(user_id, todo_id, priority=priority) is not None:
                updated = True
        if pinned is not None:
            if pin_todo(user_id, todo_id, pinned) is not None:
                updated = True
        if updated:
            count += 1
    return count
