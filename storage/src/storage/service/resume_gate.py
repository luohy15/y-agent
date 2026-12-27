"""Deterministic admission guard for expensive long-context resumes."""

import os
import re
import shlex
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from loguru import logger

from storage.dto.chat import Chat

_WINDOW_ENV = "Y_AGENT_RESUME_WARM_WINDOW_SECONDS"
_WINDOW_DEFAULT = 300
_LIMIT_ENV = "Y_AGENT_RESUME_CONTEXT_LIMIT"
_LIMIT_DEFAULT = 100000
_ENV_TOKEN = re.compile(r"0|[1-9][0-9]*")
_window_cache = {"raw": None, "value": _WINDOW_DEFAULT, "seen": False}
_limit_cache = {"raw": None, "value": _LIMIT_DEFAULT, "seen": False}


CONTEXT_LIMIT_REASON = "resume_context_limit"
IMPORTED_ARCHIVE_REASON = "imported_archive"
# Chat origins that are read-only imported archives (todo 4988).
IMPORTED_ORIGINS = frozenset({"codex_desktop"})


class ChatReadOnly(Exception):
    # Closed machine reason for the resume gate. It also rides in
    # `chat_read_only:<reason>` wakeup/waiter errors; clients read `message`
    # and the presence of `chat_read_only`, not this string.
    reason = CONTEXT_LIMIT_REASON

    def __init__(self, measured_tokens: int = None, limit_tokens: int = None, handoff=None,
                 *, reason: str = None, message: str = None):
        if reason is not None:
            self.reason = reason
        self.measured_tokens = measured_tokens
        self.limit_tokens = limit_tokens
        self.handoff = handoff or {}
        if message is None:
            message = (
                f"Chat is read-only: its latest prompt ({measured_tokens:,} tokens) "
                f"reached the resume limit ({limit_tokens:,} tokens). Continue in a new chat from durable state."
            )
        super().__init__(message)

    def detail(self) -> dict:
        payload = {
            "code": "chat_read_only", "reason": self.reason, "message": str(self),
            "handoff": self.handoff,
        }
        if self.reason == CONTEXT_LIMIT_REASON:
            payload["measured_tokens"] = self.measured_tokens
            payload["limit_tokens"] = self.limit_tokens
        return payload


def is_imported_archive(chat: Chat) -> bool:
    return getattr(chat, "origin", None) in IMPORTED_ORIGINS


def imported_archive_refusal() -> ChatReadOnly:
    """Read-only refusal for an imported Codex Desktop archive chat."""
    return ChatReadOnly(
        reason=IMPORTED_ARCHIVE_REASON,
        message="Chat is read-only: it is an imported Codex Desktop archive and accepts no new messages.",
    )


def measure(chat: Chat):
    return chat.prompt_tokens()


@dataclass(frozen=True)
class Measurement:
    """One decision's trusted prompt size. `tokens` is None when it is unknown."""

    tokens: int | None
    source: str
    request_id: str | None = None
    session_id: str | None = None
    requested_at: str | None = None


UNKNOWN = Measurement(None, "unknown")
_BOUNDARY_UNKNOWN = object()
_PROMPT_COUNTERS = ("input_tokens", "cache_read_tokens", "cache_creation_tokens")
# Agentic backends resume a session handle and can be gated. Inline backends
# and fresh chats never reach the gate.
AGENTIC_BACKENDS = frozenset({"claude_code", "codex", "pi", "dsh"})
# Persisted provenance values whose counters are prompt occupancy of the final
# request. Every other explicit marker is newer untrusted evidence.
_PROMPT_SOURCES = ("main_request", "codex_request", "pi_request", "dsh_request")
# The stored-row fallback predates provenance and exists only for this backend.
_ROW_FALLBACK_BACKEND = "claude_code"


def _env_nonnegative_int(env_name, default, cache):
    """Unset uses `default`; only a canonical nonnegative integer overrides it."""
    raw = os.environ.get(env_name)
    if cache["seen"] and cache["raw"] == raw:
        return cache["value"]
    if raw is None:
        value = default
    elif _ENV_TOKEN.fullmatch(raw):
        value = int(raw)
    else:
        logger.warning("invalid {}; using {}", env_name, default)
        value = default
    cache.update(seen=True, raw=raw, value=value)
    return value


def warm_window_seconds():
    """Grace period in seconds. Unset is 300; `0` disables only the grace period."""
    return _env_nonnegative_int(_WINDOW_ENV, _WINDOW_DEFAULT, _window_cache)


def context_limit():
    """Global resume limit in prompt tokens. Unset is 100000; `0` disables the gate."""
    return _env_nonnegative_int(_LIMIT_ENV, _LIMIT_DEFAULT, _limit_cache)


def decision_clock(now=None):
    """Aware UTC clock for one gate decision. A naive value is not a usable clock."""
    clock = datetime.now(timezone.utc) if now is None else now
    if not isinstance(clock, datetime) or clock.tzinfo is None:
        return None
    return clock.astimezone(timezone.utc)


def age_exceeds_window(requested_at, clock, window=None):
    """True only for a reliable timestamp strictly older than the window.

    Missing, naive, malformed, nonfinite, and future values fail open. Exact
    equality with the window is still inside it. Age is not rounded.
    """
    if clock is None:
        return False
    when = _parse_requested_at(requested_at)
    if when is None or when > clock:
        return False
    if window is None:
        window = warm_window_seconds()
    return clock - when > timedelta(seconds=window)


def effective_limit(bot_config):
    """The bot's own limit, else the global default for every agentic backend.

    Backend eligibility is the caller's: this stays keyed on the bot only, so
    the same limit applies to a `claude_code`, `codex`, `pi` or `dsh` launch.
    `0` disables the gate for that bot.
    """
    if bot_config is None:
        return None
    limit = bot_config.resume_context_limit
    if limit is None:
        limit = context_limit()
    return limit if limit > 0 else None


def pick_limit(current_limit, pending_limit, measured):
    """Current bot wins when it is already over its limit; otherwise the tighter one."""
    if current_limit is not None and measured is not None and measured >= current_limit:
        return current_limit
    limits = [value for value in (current_limit, pending_limit) if value is not None]
    return min(limits) if limits else None


def limit_bounds(user_id: int, chat: Chat, bot_name=None, bot_tier=None, *, configs=None):
    """Current and pending limits. No usage read, so admission can do this before the lock.

    `configs` is the owner's prefetched bot-config list (todo 5116); when
    supplied, resolution reads no bot config table.
    """
    from agent.config import _resolve_named, resolve_pinned_bot_config
    from storage.dto.bot import entry_names

    if chat.backend not in AGENTIC_BACKENDS or not chat.external_id:
        return None, None
    current = _resolve_named(user_id, chat.bot_name, backend=chat.backend, configs=configs)
    current_limit = effective_limit(current)
    pending_limit = None
    if bot_name and bot_name != chat.bot_name:
        config = resolve_pinned_bot_config(user_id, bot_name, bot_tier, configs=configs)
        if config and chat.backend not in entry_names(config):
            config = None
        if config is None:
            config = current
        pending_limit = effective_limit(config)
    return current_limit, pending_limit


def resolve_limit(user_id: int, chat: Chat, bot_name=None, bot_tier=None, *, measured=None, configs=None):
    current_limit, pending_limit = limit_bounds(user_id, chat, bot_name, bot_tier, configs=configs)
    if measured is None:
        measured = measure(chat)
    return pick_limit(current_limit, pending_limit, measured)


def _parse_requested_at(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _message_floor(chat: Chat, pending_input_ids, boundary_reliable: bool):
    """Latest persisted user-message time, excluding this launch's pending inputs.

    Millisecond `unix_timestamp` values match the chat DTO. A missing or
    non-integer stamp makes the boundary unreliable. Refusal notices are
    assistant messages and do not count.
    """
    if not boundary_reliable:
        return _BOUNDARY_UNKNOWN
    pending = {item for item in (pending_input_ids or ()) if item}
    latest = None
    for msg in chat.messages or []:
        if getattr(msg, "role", None) != "user":
            continue
        if getattr(msg, "id", None) in pending:
            continue
        stamp = getattr(msg, "unix_timestamp", None)
        if isinstance(stamp, bool) or not isinstance(stamp, int):
            return _BOUNDARY_UNKNOWN
        if latest is None or stamp > latest:
            latest = stamp
    if latest is None:
        return None
    try:
        return datetime.fromtimestamp(latest / 1000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return _BOUNDARY_UNKNOWN


def _row_measurement(rows, floor, now, session_id: str, chat_id: str):
    """Validate the newest row only. The second row exists to detect a tie."""
    from storage.service.chat_request_usage import REQUESTED_AT_FUTURE, _counter

    if not rows:
        return UNKNOWN
    parsed = [_parse_requested_at(getattr(row, "requested_at", None)) for row in rows]
    if any(item is None for item in parsed) or (len(parsed) > 1 and parsed[0] == parsed[1]):
        return UNKNOWN
    newest = rows[0]
    if getattr(newest, "session_id", None) != session_id or getattr(newest, "chat_id", None) != chat_id:
        return UNKNOWN
    when = parsed[0]
    if when > now + REQUESTED_AT_FUTURE or floor is _BOUNDARY_UNKNOWN or (floor is not None and when < floor):
        return UNKNOWN
    if getattr(newest, "usage_state", None) != "observed":
        return UNKNOWN
    counters = []
    for name in _PROMPT_COUNTERS:
        value = _counter(getattr(newest, name, None))
        if value is None:
            return UNKNOWN
        counters.append(value)
    request_id = getattr(newest, "request_id", None)
    if not isinstance(request_id, str) or not request_id:
        return UNKNOWN
    if floor is not None and when == floor:
        from loguru import logger

        logger.info("resume_gate freshness boundary equal at stored timestamp precision")
    return Measurement(sum(counters), "request_usage", request_id, session_id, when.isoformat())


def resolve_measurement(user_id: int, chat: Chat, *, session=None, pending_input_ids=None,
                        live_steer: bool = False, limit_applicable: bool = True,
                        boundary_reliable: bool = True, now=None):
    """Trusted prompt evidence for one decision, or unknown. At most one usage read.

    Each backend reports the occupancy of the final request under its own
    provenance marker. The stored-row fallback exists only for legacy
    `claude_code` chats; a Codex, Pi or dsh chat with no persisted request
    source is unknown, and its turn delta is never used as context.
    """
    if live_steer or not limit_applicable or chat.backend not in AGENTIC_BACKENDS or not chat.external_id:
        return UNKNOWN
    source = chat.context_usage_source
    if source in _PROMPT_SOURCES:
        tokens = chat.prompt_tokens()
        if tokens is None:
            return UNKNOWN
        stamp = chat.context_usage_requested_at
        if not isinstance(stamp, str) or not stamp:
            stamp = None
        return Measurement(tokens, source, requested_at=stamp)
    if source is not None:
        return UNKNOWN
    if chat.backend != _ROW_FALLBACK_BACKEND:
        return UNKNOWN
    floor = _message_floor(chat, pending_input_ids, boundary_reliable)
    if floor is _BOUNDARY_UNKNOWN:
        return UNKNOWN
    from storage.repository import chat_request_usage as usage_repo

    rows = usage_repo.latest_session_rows(user_id, chat.id, chat.external_id, session=session)
    if rows is None:
        return UNKNOWN
    return _row_measurement(rows, floor, now or datetime.now(timezone.utc), chat.external_id, chat.id)


def policy_refusal(user_id: int, chat: Chat, measurement, current_limit, pending_limit, now=None):
    """Current-first refusal at one clock. The caller supplies both limits.

    A requested bot is never allowed to replace the current bot's limit once the
    measurement is already over it. The clock is the caller's; this does not
    read the chat's bot again.
    """
    if measurement is None:
        measurement = UNKNOWN
    clock = decision_clock(now)
    limit = pick_limit(current_limit, pending_limit, measurement.tokens)
    if limit is None or measurement.tokens is None or measurement.tokens < limit:
        return None
    if not age_exceeds_window(measurement.requested_at, clock):
        return None
    return ChatReadOnly(measurement.tokens, limit, build_handoff(user_id, chat))


def evaluate(user_id: int, chat: Chat, bot_name=None, bot_tier=None, *, bot_config=None,
             measurement=None, pending_input_ids=None, session=None, boundary_reliable: bool = True,
             now=None, configs=None):
    """Evaluate a resume, including worker launches whose reservation is running.

    Over-limit size refuses only when the measurement's own timestamp is strictly
    older than the warm window. Unknown or future age does not refuse.
    Imported archive chats are always read-only (todo 4988).

    `configs` is the owner's prefetched bot-config list (todo 5116); limits are
    resolved once from it instead of reading bot config rows per step.
    """
    if is_imported_archive(chat):
        return imported_archive_refusal()
    if chat.backend not in AGENTIC_BACKENDS or not chat.external_id:
        return None
    clock = decision_clock(now)
    current_limit = pending_limit = None
    if bot_config is None:
        current_limit, pending_limit = limit_bounds(user_id, chat, bot_name, bot_tier, configs=configs)
    if measurement is None:
        if bot_config is not None:
            applicable = effective_limit(bot_config) is not None
        else:
            applicable = current_limit is not None or pending_limit is not None
        measurement = resolve_measurement(
            user_id, chat, session=session, pending_input_ids=pending_input_ids,
            limit_applicable=applicable, boundary_reliable=boundary_reliable, now=clock,
        )
    limit = (effective_limit(bot_config) if bot_config is not None
             else pick_limit(current_limit, pending_limit, measurement.tokens))
    if limit is None or measurement.tokens is None or measurement.tokens < limit:
        return None
    if not age_exceeds_window(measurement.requested_at, clock):
        return None
    return ChatReadOnly(measurement.tokens, limit, build_handoff(user_id, chat))


def append_refusal_notice(user_id: int, chat_id: str, event_id: str, refusal: ChatReadOnly):
    from storage.entity.dto import Message
    from storage.service.chat import append_message_sync
    from storage.util import get_unix_timestamp, get_utc_iso8601_timestamp

    try:
        append_message_sync(chat_id, Message(
            id=f"msg_resume_gate_{event_id}", role="assistant",
            content=f"Scheduled delivery refused (chat_read_only:{refusal.reason}). {refusal}",
            timestamp=get_utc_iso8601_timestamp(), unix_timestamp=get_unix_timestamp(),
        ), user_id=user_id)
    except Exception:
        logger.exception("Unable to append resume-gate notice for chat {}", chat_id)


def build_handoff(user_id: int, chat: Chat) -> dict:
    from storage.service import note, note_todo_relation, todo

    progress = ""
    paths = []
    if chat.trace_id:
        task = todo.get_todo(user_id, chat.trace_id)
        if task:
            progress = (task.progress or "")[:600]
            ids = note_todo_relation.list_by_todo(user_id, chat.trace_id)[:10]
            paths = [n.content_key for n in note.get_notes_by_ids(user_id, ids) if n.content_key][:10]
    prompt = (
        f"Continue trace {chat.trace_id or '(untraced)'} from read-only chat {chat.id}; "
        "read the todo progress and associated notes; do not replay the old transcript."
    )
    if progress:
        prompt += f"\nProgress: {progress}"
    if paths:
        prompt += "\nNotes: " + ", ".join(paths)
    args = ["y", "chat", "--new"]
    for flag, value in (("--trace-id", chat.trace_id), ("--role", chat.role),
                        ("--skill", chat.skill), ("--work-dir", chat.work_dir),
                        ("--bot", chat.bot_name)):
        if value:
            args.extend((flag, value))
    args.extend(("-m", prompt))
    return {
        "source_chat_id": chat.id, "trace_id": chat.trace_id, "topic": chat.topic, "role": chat.role,
        "skill": chat.skill, "work_dir": chat.work_dir, "bot_name": chat.bot_name,
        "todo_id": chat.trace_id, "progress": progress, "note_paths": paths,
        "prompt": prompt, "command": shlex.join(args),
    }
