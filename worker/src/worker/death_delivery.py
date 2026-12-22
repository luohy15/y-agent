"""Owner-bound terminal failure persistence and delivery. No success hooks."""
import json
import re

from loguru import logger
from storage.role import effective_role
from storage.repository.chat import is_general_manager

from storage.service import chat as chat_service
from worker.process_manager import get_process, get_running_processes


def current_run(chat_id, proc):
    current = get_process(chat_id)
    return bool(proc.get("started_at") and current.get("started_at") == proc["started_at"]
                and current.get("user_id") == proc["user_id"]
                and current.get("trace_id") == proc.get("trace_id"))


def parent_id(chat):
    first = next((m for m in chat.messages if m.role == "user"), None)
    if not first or not isinstance(first.content, str):
        return None
    line = first.content.split("\n", 1)[0]
    if not re.fullmatch(r"\[(?:[a-z_]+:[^\s\[\]]+)(?: [a-z_]+:[^\s\[\]]+)*\]", line):
        return None
    pairs = [part.split(":", 1) for part in line[1:-1].split(" ")]
    fields = dict(pairs)
    if len(fields) != len(pairs):
        return None
    target = fields.get("from_chat")
    if (fields.get("trace") != chat.trace_id or fields.get("to_chat") != chat.id
            or not target or target == chat.id):
        return None
    return target


async def persist_terminal(chat_id, proc, result, outcome="error"):
    """Serialize against accepts, reload messages, reject obsolete completions."""
    from storage.database.base import get_db
    from storage.entity.chat import ChatEntity
    from storage.repository.todo import lock_todo
    from storage.repository.chat import _entity_to_chat, _extract_search_text, _chat_status
    from storage.util import get_utc_iso8601_timestamp
    from worker.monitor import _apply_completion_metadata

    with get_db() as session:
        lock_todo(session, proc["user_id"], proc.get("trace_id"))
        row = session.query(ChatEntity).filter_by(
            user_id=proc["user_id"], chat_id=chat_id).with_for_update().first()
        if (not row or (effective_role(row.role, row.topic) != "manager" and row.trace_id != proc.get("trace_id"))
                or not current_run(chat_id, proc)):
            return None
        from worker.process_manager import complete_current_process
        if outcome is not None and not complete_current_process(chat_id, proc, outcome):
            return None
        chat = _entity_to_chat(row)
        chat.running = outcome is None and not chat.interrupted
        if chat.running:
            chat.run_seq = (chat.run_seq or 0) + 1
        _apply_completion_metadata(chat, result, result.get("result_data"), proc, chat_id)
        chat.update_time = get_utc_iso8601_timestamp()
        row.json_content = json.dumps(chat.to_dict())
        row.external_id = chat.external_id
        row.status = _chat_status(chat)
        row.search_text = _extract_search_text(chat)
        return chat


def inbox_fault_detail(prefix: str, error_text: str) -> str:
    """Owner-notice detail for the inbox arm: keep the structural prefix, drop a credential-shaped tail."""
    from storage.service import todo_notice
    excerpt = todo_notice.notice_excerpt(error_text)
    return f"{prefix} {excerpt}" if excerpt else prefix


async def deliver_death(chat_id, proc, outcome, error):
    from storage.service import gateway as gateway_service
    from storage.service import todo as todo_service
    from storage.service import todo_notice, user_preference as user_pref_service
    from storage.entity.chat import ChatEntity

    user_id = proc["user_id"]
    chat = await chat_service.get_chat(user_id, chat_id)
    if (not chat or (chat.role != "manager" and chat.trace_id != proc.get("trace_id")) or chat.running
            or not current_run(chat_id, proc)):
        return "obsolete"
    chat_service.mark_chat_completion_unread(user_id, chat_id)
    # The trace's task language (todo 4687) wins over the owner's account
    # preference; a manager chat has no trace and reads the account value.
    language = user_pref_service.resolve_trace_language(user_id, chat.trace_id)
    trace_id = chat.trace_id or "unknown"
    prefix = todo_notice.fault_sentence(
        "death_manager", language, todo_id=trace_id, chat_id=chat_id, outcome=outcome)
    inbox_prefix = todo_notice.fault_sentence(
        "death", language, todo_id=trace_id, chat_id=chat_id, outcome=outcome)
    error_text = str(error or "No error detail available.")[:1800]
    text = f"{prefix} {error_text}"
    if chat.role == "manager":
        if not is_general_manager(chat):
            return "no-trace"
        try:
            if gateway_service.send(user_id, text, message_type="death_notice"):
                return "role"
        except Exception:
            logger.warning("Death role delivery failed: chat_id={}", chat_id)
    else:
        target_id = parent_id(chat)
        parent = await chat_service.get_chat(user_id, target_id) if target_id else None
        if parent and parent.trace_id == chat.trace_id and parent.role != "manager":
            # Agent-to-agent dispatch stays English regardless of the owner's
            # preference (todo 4492): only the user-facing manager text follows it.
            english_prefix = todo_notice.fault_sentence(
                "death_manager", "en", todo_id=trace_id, chat_id=chat_id, outcome=outcome)
            parent_text = f"{english_prefix} {error_text}"
            try:
                await chat_service.deliver_dispatch(
                    user_id, parent, parent_text, trace_id=chat.trace_id,
                    from_chat_id=chat_id, from_role=chat.role, role=parent.role,
                    work_dir=parent.work_dir,
                )
                return "parent"
            except Exception:
                logger.warning("Death parent delivery failed: chat_id={}", chat_id)
    if not chat.trace_id:
        return "no-trace"
    todo = todo_service.get_todo(user_id, chat.trace_id)
    if not todo:
        return "no-todo"

    from storage.repository import dev_release as dev_release_repo

    def recheck(session, row):
        # A pending publication-slot registration on this trace is an explained
        # wait, not unexplained silence (todo 3506 S2: no more awaiting=external
        # park write, the watchdog/death path reads the waiter table directly).
        if dev_release_repo.has_pending_waiter(session, user_id, chat.trace_id):
            return None
        if not current_run(chat_id, proc):
            return None
        rows = session.query(ChatEntity).filter_by(user_id=user_id, trace_id=chat.trace_id).all()
        ids = {r.chat_id for r in rows}
        for record in get_running_processes():
            if record.get("user_id") == user_id and (
                record.get("trace_id") == chat.trace_id or record.get("chat_id") in ids
            ):
                return None
        if any(r.chat_id != chat_id and (r.updated_at_unix or 0) >= proc["started_at"] * 1000 for r in rows):
            return None
        return inbox_fault_detail(inbox_prefix, error_text), chat_id, False

    try:
        _todo, changed = todo_service.claim_fault(
            user_id, chat.trace_id, expected_updated_at_unix=todo.updated_at_unix,
            recheck=recheck, language=language,
        )
        return "inbox" if changed else "suppressed"
    except Exception:
        logger.exception("Death inbox evidence or delivery failed: chat_id={}", chat_id)
    return "suppressed"
