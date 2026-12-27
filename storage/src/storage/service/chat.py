import asyncio
import json
import re
import sys
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, List, Optional

from loguru import logger

from storage.entity.dto import Chat, Message, trailing_user_messages
from storage.repository import chat as chat_repo
from storage.service import resume_gate
from storage.repository.chat import ChatSummary

from storage.repository.chat import ChatIdCollision
from storage.util import get_utc_iso8601_timestamp, get_unix_timestamp, generate_message_id, generate_unique_id, build_message_path

IS_WINDOWS = sys.platform == 'win32'

# Generated chat_id creation retries the full allocate+insert on ChatIdCollision
# (plan 3131 D3). Caller-supplied ids never enter this loop.
CHAT_ID_CREATE_ATTEMPTS = 5

# Bound synchronous phase-worker lookup work, not worker age or retirement.
# Budget exhaustion fails open and may omit a candidate at any age.
PHASE_WORKER_MAX_ROWS = 20
PHASE_WORKER_MAX_JSON_CHARS = 1_000_000
PHASE_WORKER_STATEMENT_TIMEOUT_SECONDS = 1.0
PHASE_PATTERN = re.compile(r"\b(design|plan|impl|review|deploy)\s+phase\b", re.IGNORECASE)

CONTEXT_HANDOFF_RATIO = 0.50
# The reminder fires once used tokens exceed the smaller of this ratio's share
# of the context window or the absolute cap below, so a 200k-window bot fires
# at 50% usage (100k tokens) while a 1M-window (fable-class) bot fires at 20%
# usage (200k tokens) - the same absolute token budget either way, rather than
# a flat ratio that would fire 5x earlier in absolute terms on the 200k bot.
CONTEXT_HANDOFF_ABSOLUTE_TOKENS = 200_000
# Leaves this much room between the advisory threshold and the resume gate so
# the receiving session gets at least one accepted message to act on before the
# gate refuses the next one (20% of the gate, at most 20k tokens).
CONTEXT_HANDOFF_GATE_HEADROOM_TOKENS = 20_000
# The user-facing notice fires once per chat on the first accepted message at
# this share of the gate, while a handoff can still be made.
CONTEXT_HANDOFF_NOTICE_RATIO = 0.85
HANDOFF_NOTICE_ROLES = ("leader", "manager")
HANDOFF_REMINDER_MARKER = "[context-handoff-reminder]"
# Marker of the one machine turn a settled chat gets inside the gate headroom,
# so the session can record durable state and hand off instead of becoming
# read-only without notice (plan-4648 P3).
HANDOFF_DISPATCH_MARKER = "[context-handoff-turn]"

# Persistent Manager identities (todo 4959, tag-unified in todo 5051): the
# general root Manager plus one tag Manager per registered tag. Tag Managers
# load the tag-manager skill; the old module-manager name stays a runtime alias
# until the one-shot skill row backfill retires it.
GENERAL_MANAGER_IDENTITY = chat_repo.MANAGER_IDENTITY_GENERAL
TAG_MANAGER_SKILL = "tag-manager"
LEGACY_MODULE_MANAGER_SKILL = "module-manager"
_SKILL_ALIASES = {LEGACY_MODULE_MANAGER_SKILL: TAG_MANAGER_SKILL}


def canonical_skill_name(skill: Optional[str]) -> Optional[str]:
    """Map retired skill names to their current name (module-manager alias)."""
    if not skill:
        return skill
    return _SKILL_ALIASES.get(skill, skill)


class ManagerIdentityError(ValueError):
    """Unknown or malformed Manager identity / module tag."""


class ManagerHandoffError(ValueError):
    """Handoff was requested from an invalid source or target."""


def effective_manager_identity(chat: Chat) -> str:
    """Effective root Manager identity ("" for non-root chats)."""
    return chat_repo.effective_manager_identity(
        chat.role, chat.topic, chat.manager_identity,
    )


def manager_identity_tag(identity: str) -> str:
    """Bare tag for a Manager identity ("" for general/non-root)."""
    return chat_repo.manager_identity_tag(identity)


def validate_manager_identity(user_id: int, identity: str) -> str:
    """Resolve `general` or any registered tag in the owner's vocabulary."""
    if not isinstance(identity, str) or not identity or identity != identity.strip():
        raise ManagerIdentityError("manager identity must be a non-empty tag")
    if identity == GENERAL_MANAGER_IDENTITY:
        return identity
    from storage.service import tag as tag_service

    if not tag_service.vocabulary_has_tag(user_id, identity):
        raise ManagerIdentityError(
            f"unknown manager tag: {identity!r}; register it in the tag vocabulary first (y tag create {identity})"
        )
    return identity


def _manager_skill(identity: str) -> Optional[str]:
    return TAG_MANAGER_SKILL if identity != GENERAL_MANAGER_IDENTITY else None


def tag_manager_chat(user_id: int, chat: Chat) -> None:
    """Write the chat's bare tag for a tag Manager session."""
    tag = manager_identity_tag(effective_manager_identity(chat))
    if not tag:
        return
    from storage.service import tag as tag_service

    tag_service.add_tags(user_id, "chat", chat.id, [tag])


def handoff_threshold(window, limit=None):
    """Advisory threshold in prompt tokens: 50% of the window, capped at 200k.

    `limit` is the resume gate this send is judged by; when known the threshold
    is clamped below it. That clamp is ordering, not gate policy: the gate
    refuses what it accepts at `limit`, so a reminder above the gate could never
    arrive (plan-4648 P1).
    """
    threshold = min(window * CONTEXT_HANDOFF_RATIO, CONTEXT_HANDOFF_ABSOLUTE_TOKENS)
    if limit is not None and limit > 0:
        headroom = min(CONTEXT_HANDOFF_GATE_HEADROOM_TOKENS, int(limit * 0.2))
        threshold = min(threshold, limit - headroom)
    return threshold


def handoff_dispatch_threshold(limit):
    """Prompt occupancy at which a settled chat earns one machine handoff turn.

    This is the gate-adjacent band, not the earlier advisory reminder: the chat
    must still be able to accept the machine turn itself, so the band stops
    short of the gate by the same headroom `handoff_threshold` uses
    (plan-4648 P3).
    """
    if limit is None or limit <= 0:
        return None
    headroom = min(CONTEXT_HANDOFF_GATE_HEADROOM_TOKENS, int(limit * 0.2))
    return limit - headroom


def chat_message_bounds(user_id: int, chat_ids: list[str]) -> dict:
    """Project only transcript endpoints; malformed or encrypted data has no bounds."""
    from sqlalchemy import text
    from storage.database.base import get_db

    query = text("""
        WITH transcripts AS MATERIALIZED (
            SELECT chat_id, enc_version,
                   CASE WHEN enc_version = 0 AND pg_input_is_valid(json_content, 'jsonb')
                        THEN CAST(json_content AS jsonb) -> 'messages' END AS messages
            FROM chat WHERE user_id = :owner AND chat_id = ANY(:ids)
        )
        SELECT chat_id, enc_version,
               left(messages -> 0 ->> 'timestamp', 65) AS first_message_at,
               left(messages -> -1 ->> 'timestamp', 65) AS last_message_at
        FROM transcripts
    """)

    def timestamp(value):
        if not value or len(value) > 64 or "T" not in value:
            return None
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        return value if parsed.tzinfo is not None else None

    with get_db() as db:
        return {
            row.chat_id: {
                "enc_version": row.enc_version,
                "first_message_at": timestamp(row.first_message_at),
                "last_message_at": timestamp(row.last_message_at),
            }
            for row in db.execute(query, {"owner": user_id, "ids": chat_ids})
        }


def voice_link_payloads(message: Message) -> List[Dict]:
    """Derived index rows for a voice message, one per take (todo 4489).

    Reads the multi-take `{"takes": [...]}` shape and the legacy single
    `{take_id, duration_ms}` shape, deduped by take id in message order. The
    message JSON stays the source of truth; these payloads carry ids and the
    message time only, never the message body or an excerpt.
    """
    if not isinstance(message.id, str) or not message.id:
        return []
    if not isinstance(message.unix_timestamp, int) or isinstance(message.unix_timestamp, bool):
        return []
    voice = message.voice
    if not isinstance(voice, dict):
        return []
    takes = voice.get("takes")
    if isinstance(takes, list):
        refs = takes
    elif voice.get("take_id"):
        refs = [voice]
    else:
        return []
    payloads, seen = [], set()
    for ref in refs:
        take_id = ref.get("take_id") if isinstance(ref, dict) else None
        if not isinstance(take_id, str) or not take_id or "\0" in take_id:
            continue
        if take_id in seen:
            continue
        seen.add(take_id)
        payloads.append({
            "take_id": take_id,
            "message_id": message.id,
            "message_unix_timestamp": message.unix_timestamp,
        })
    return payloads


def voice_take_links(user_id: int, take_ids: List[str]) -> Dict[str, Dict]:
    """Map each owned take id to the inbound chat message that produced it.

    Owner-scoped and bounded by the caller. A take with no message (an
    uploaded file, a cancelled draft, or a message accepted before this index
    existed) is absent from the result. Never returns the message body.
    """
    from sqlalchemy import and_
    from storage.crypto.orm import open_projected
    from storage.database.base import get_db
    from storage.entity.chat import ChatEntity, ChatVoiceMessageEntity

    if not take_ids:
        return {}
    with get_db() as session:
        rows = (
            session.query(
                ChatVoiceMessageEntity.take_id,
                ChatVoiceMessageEntity.chat_id,
                ChatVoiceMessageEntity.message_id,
                ChatVoiceMessageEntity.message_unix_timestamp,
                ChatEntity.title,
                ChatEntity.enc_version,
            )
            .outerjoin(
                ChatEntity,
                and_(
                    ChatEntity.user_id == ChatVoiceMessageEntity.user_id,
                    ChatEntity.chat_id == ChatVoiceMessageEntity.chat_id,
                ),
            )
            .filter(
                ChatVoiceMessageEntity.user_id == user_id,
                ChatVoiceMessageEntity.take_id.in_(take_ids),
            )
            .all()
        )
        return {
            row.take_id: {
                "chat_id": row.chat_id,
                "chat_title": open_projected(
                    session, user_id=user_id, table="chat", column="title",
                    public_id=row.chat_id, enc_version=row.enc_version, value=row.title,
                ) or "",
                "message_id": row.message_id,
                "message_unix_timestamp": row.message_unix_timestamp,
            }
            for row in rows
        }


def context_prompt_tokens(chat: Chat) -> Optional[int]:
    """Prefer measured prompt context; retain only the legacy unknown-source fallback."""
    measured = chat.prompt_tokens()
    if measured is not None:
        return measured
    if chat.context_usage_source is not None or chat.input_tokens is None:
        return None
    return chat.used_tokens()


def build_target_reuse_check(chat: Chat, *, from_chat_id=None, from_role=None, limit=None):
    """Advisory snapshot before reuse, never a send gate or live usage claim.

    Coordinator targets (`leader` / `manager`) only advise a human send or a
    manager dispatch: a callback from a worker cannot act on advice about its
    target, and only those senders can restart the coordinator (plan-4648 P2).
    `limit` is the resume gate this send is judged by; the threshold is clamped
    below it.
    """
    if chat.role in {"leader", "manager"}:
        if from_chat_id and from_role != "manager":
            return None, None
    elif not from_chat_id:
        return None, None
    prefix = "running_" if chat.running else ""
    tokens = chat.prompt_tokens()
    window = chat.context_window
    if tokens is None or not window or window <= 0:
        return prefix + "unknown", None
    try:
        observed = datetime.fromisoformat(chat.context_usage_requested_at.replace("Z", "+00:00"))
        if observed.tzinfo is None or observed > datetime.now(timezone.utc):
            return prefix + "unknown", None
        last_user = max((m.unix_timestamp for m in chat.messages if m.role == "user"), default=0)
    except (AttributeError, TypeError, ValueError):
        return prefix + "unknown", None
    if observed.timestamp() * 1000 < last_user:
        return prefix + "stale", None
    if tokens <= handoff_threshold(window, limit):
        return prefix + "under", None
    return prefix + "over", (
        f"Target chat {chat.id}: last settled at {chat.context_usage_requested_at}, "
        f"{tokens:,} prompt tokens ({tokens / window:.0%} of its context window), "
        "over the handoff threshold. Message accepted, reuse was not prevented. "
        "Record durable state at a safe boundary and use --new for subsequent work; "
        "do not duplicate this accepted assignment."
    )


def build_handoff_reminder(chat: Chat, ratio: float, limit: Optional[int] = None) -> str:
    """Build the (role-agnostic) handoff reminder for an over-threshold send.

    Wording is grounded in the AGENTS.md "Context handoff" playbook (todo 2976):
    it defers the parent-vs-self-restart classification to the session itself
    rather than branching on chat.role / chat.skill here, since the session
    knows its own tree position better than the send pipeline does.
    """
    pct = round(ratio * 100)
    used = context_prompt_tokens(chat)
    gate = (
        f" The resume gate refuses this chat at {limit:,} tokens; hand off "
        "before that."
        if limit and limit > 0 else ""
    )
    return (
        f"{HANDOFF_REMINDER_MARKER} This session is at {pct}% of its context "
        f"window ({used:,} tokens used) and has crossed the handoff threshold."
        f"{gate} Wrap up at a clean boundary and hand off per AGENTS.md 'Context "
        "handoff': if a parent is awaiting your result, record durable state "
        "in the todo and callback to the parent (do not self-restart); "
        "otherwise restart yourself into a fresh session per your skill's "
        "Session restart section."
    )


def maybe_append_handoff_reminder(chat: Chat, content: str, limit: Optional[int] = None) -> str:
    """Prepend a handoff reminder (after trace metadata) when over threshold.

    `limit` is the resume gate this send is judged by; when known the threshold
    is clamped below it so the reminder can arrive before the gate refuses.
    No-op when: usage is unknown (ratio is None), usage is at/under the
    clamped advisory threshold, or a trailing user message (since the last
    non-user message) already carries the marker (one reminder per pending
    batch, see plan-2951 I2). The gate's own refusal decision is independent:
    it never reads the reminder threshold.
    """
    used = context_prompt_tokens(chat)
    if used is None or not chat.context_window or chat.context_window <= 0:
        return content
    ratio = used / chat.context_window
    threshold_tokens = handoff_threshold(chat.context_window, limit)
    if used <= threshold_tokens:
        return content
    reminder = build_handoff_reminder(chat, ratio, limit)

    for msg in trailing_user_messages(chat.messages):
        msg_content = msg.content if isinstance(msg.content, str) else str(msg.content)
        if HANDOFF_REMINDER_MARKER in msg_content:
            return content

    first, separator, rest = content.partition("\n")
    if first.startswith("[trace:") and first.endswith("]") and separator:
        return f"{first}\n{reminder}\n\n{rest}"
    return f"{reminder}\n\n{content}"


def build_handoff_dispatch(chat: Chat, tokens: int, limit: int) -> str:
    """The one machine turn a settled chat gets to hand off before the gate.

    Wording defers parent-vs-self classification to the session's own tree
    position, like `build_handoff_reminder`; only the leader restart command is
    spelled out because the coordinator owns that release-plus-successor step.
    """
    pct = round(tokens / limit * 100)
    trace = (chat.trace_id or "").strip()
    state = (
        f"is at {tokens:,} prompt tokens ({pct}% of its {limit:,}-token resume "
        "gate) and turns read-only at that gate"
        if tokens < limit else
        f"is at {tokens:,} prompt tokens, past its {limit:,}-token resume gate"
    )
    return (
        f"{HANDOFF_DISPATCH_MARKER} Handoff turn: this chat {state}. Start no "
        "new work.\n"
        "Record durable state now (todo progress and the linked note: done, "
        "remaining, exact next step), then hand off per AGENTS.md 'Context "
        "handoff':\n"
        f"- role `leader`: if you hold the todo claim, `y todo release {trace} "
        "--handoff \"done=<finished> next=<next step> children=<chat ids|none> "
        "facts=<state a successor cannot re-derive|none> changed=<old values this "
        "phase invalidated|none>\"` (max 1500 characters; over 1000 must carry "
        "facts= and changed=), then spawn one successor on this trace (`y "
        "chat --role leader --skill leader --new`, with the same `--trace-id` and "
        "`--work-dir`; resolve its bot first with `y bot resolve --role leader "
        f"--trace-id {trace}`) and stop.\n"
        "- any other chat: finish with your normal terminal callback to "
        "`from_chat` (or a local report when the dispatch carried `from:manager`), "
        "then stop; never restart yourself.\n"
        "This instruction arrives once; do not repeat it."
    )


def handoff_dispatch_skip_reason(chat: Chat, tokens, limit, *, trace_running: bool) -> Optional[str]:
    """Why this settled chat gets no machine handoff turn, or None.

    Pure guards, so the closeout path and its checks agree on the ordering: one
    per chat, a real traced non-root target, measured occupancy at or above the
    gate-headroom band, and never while another chat on the trace is running (a
    child whose callback is still pending). There is no upper bound: a chat that
    overshot the gate in one turn is still inside the acceptance warm window
    right after its closeout, and the accept path refuses (and the caller
    releases) only when the gate really does.
    """
    if chat.handoff_dispatch_at:
        return "dispatched"
    if chat.interrupted:
        return "interrupted"
    if chat.role == "manager" or not (chat.trace_id or "").strip():
        return "no-target"
    if tokens is None or limit is None:
        return "unknown"
    threshold = handoff_dispatch_threshold(limit)
    if threshold is None or tokens < threshold:
        return "under"
    if trace_running:
        return "child"
    return None


def is_dev_trace(user_id: int, trace_id: str) -> bool:
    """Whether this trace is a dev trace: any chat on it runs the dev skill.

    The dsh context snapshot gate (todo 4677) asks this before rendering the
    used/window and elapsed-time facts, so a non-dev trace's launch stays
    byte-identical. An unknown trace is not a dev trace.
    """
    return chat_repo.has_dev_chat(user_id, trace_id)


def _trace_has_running_chat(user_id: int, trace_id: str, *, exclude_chat_id: str) -> bool:
    """Any other chat on the trace is still running: its callback is pending."""
    from storage.database.base import get_db
    from storage.entity.chat import ChatEntity

    with get_db() as db:
        return db.query(ChatEntity.id).filter(
            ChatEntity.user_id == user_id,
            ChatEntity.trace_id == trace_id,
            ChatEntity.chat_id != exclude_chat_id,
            ChatEntity.status == "running",
        ).first() is not None


def _leader_holds_claim(user_id: int, chat: Chat) -> bool:
    """Only the trace's current coordinator may hand off as a leader.

    A retired or superseded leader chat on the same trace must not spawn a
    second successor, so a leader dispatch requires the todo claim to name it.
    """
    from storage.service import leader_claim, todo as todo_service

    task = todo_service.get_todo(user_id, chat.trace_id)
    if task is None:
        return False
    return leader_claim.get_view(task).get("chat_id") == chat.id


async def maybe_dispatch_handoff(user_id: int, chat: Chat, *, current_limit=None,
                                 pending_limit=None) -> bool:
    """Enqueue one machine handoff turn when a settled chat nears its gate.

    A chat can grow past its resume gate between accepted messages and then
    become read-only with no chance to act. This gives it one real turn, from
    the gate-headroom band up to (and past) the gate, in which to record
    durable state and hand off (plan-4648 P3). Exactly once per chat:
    `handoff_dispatch_at` is claimed under the chat row lock before the append,
    and a dispatch that cannot be appended releases the claim. It never fires
    while another chat on the trace is running, because that chat's callback is
    still pending and the handoff must follow it, and a leader dispatch
    requires that chat to hold the todo claim. The dispatch carries the chat's
    `work_dir` so the backend resumes the same session instead of starting a
    fresh one in the node's default directory.
    """
    if current_limit is None and pending_limit is None:
        current_limit, pending_limit = resume_gate.limit_bounds(user_id, chat)
    tokens = context_prompt_tokens(chat)
    limit = resume_gate.pick_limit(current_limit, pending_limit, chat.prompt_tokens())
    trace_id = (chat.trace_id or "").strip()
    trace_running = (
        _trace_has_running_chat(user_id, trace_id, exclude_chat_id=chat.id)
        if trace_id and not chat.handoff_dispatch_at else False
    )
    reason = handoff_dispatch_skip_reason(
        chat, tokens=tokens, limit=limit, trace_running=trace_running,
    )
    if reason:
        logger.debug("handoff turn skipped chat {}: {}", chat.id, reason)
        return False
    if chat.role == "leader" and not _leader_holds_claim(user_id, chat):
        logger.debug("handoff turn skipped chat {}: not-claimant", chat.id)
        return False

    def claim(target: Chat):
        if target.handoff_dispatch_at:
            return None
        target.handoff_dispatch_at = get_utc_iso8601_timestamp()
        return target.handoff_dispatch_at

    try:
        locked, stamp = chat_repo.mutate_chat_locked(chat.id, claim, user_id=user_id)
    except Exception:
        logger.exception("handoff turn claim failed chat {}", chat.id)
        return False
    if not stamp or locked is None:
        return False

    def release(target: Chat):
        if target.handoff_dispatch_at == stamp:
            target.handoff_dispatch_at = None
        return None

    try:
        await deliver_dispatch(
            user_id, locked, build_handoff_dispatch(locked, tokens, limit),
            trace_id=locked.trace_id, work_dir=locked.work_dir,
        )
    except Exception:
        logger.exception("handoff turn enqueue failed chat {}", chat.id)
        try:
            chat_repo.mutate_chat_locked(chat.id, release, user_id=user_id)
        except Exception:
            logger.exception("handoff turn claim release failed chat {}", chat.id)
        return False
    logger.info("handoff turn enqueued chat {} at {:,}/{:,} tokens", chat.id, tokens, limit)
    return True


async def list_chats(
    user_id: int,
    limit: int = 10,
    query: Optional[str] = None,
    offset: int = 0,
    trace_id: Optional[str] = None,
    include_linked: bool = False,
    topic: Optional[str] = None,
    role: Optional[str] = None,
    skill: Optional[str] = None,
    tier: Optional[str] = None,
    bot_name: Optional[str] = None,
    status: Optional[str] = None,
    routine_id: Optional[str] = None,
    routine_name: Optional[str] = None,
    routine_only: Optional[bool] = None,
    identity: Optional[str] = None,
    tag: Optional[str] = None,
    trace_tag: Optional[str] = None,
    on: Optional[str] = None,
    from_: Optional[str] = None,
    to: Optional[str] = None,
    created_on: Optional[str] = None,
    created_from: Optional[str] = None,
    created_to: Optional[str] = None,
    updated_on: Optional[str] = None,
    updated_from: Optional[str] = None,
    updated_to: Optional[str] = None,
    sort_by: Optional[str] = None,
    sort_order: Optional[str] = None,
) -> List[ChatSummary]:
    return await chat_repo.list_chats(
        user_id,
        limit=limit, query=query, offset=offset, trace_id=trace_id,
        include_linked=include_linked, topic=topic, role=role,
        skill=skill, tier=tier, bot_name=bot_name, status=status, routine_id=routine_id, routine_name=routine_name,
        routine_only=routine_only, identity=identity, tag=tag, trace_tag=trace_tag,
        on=on, from_=from_, to=to,
        created_on=created_on, created_from=created_from, created_to=created_to,
        updated_on=updated_on, updated_from=updated_from, updated_to=updated_to,
        sort_by=sort_by, sort_order=sort_order,
    )


async def get_chat(user_id: int, chat_id: str) -> Optional[Chat]:
    return await chat_repo.get_chat(user_id, chat_id)


async def get_chat_row_version(user_id: int, chat_id: str):
    """Snapshot cache freshness metadata without reading `json_content`."""
    return await chat_repo.get_chat_row_version(user_id, chat_id)


_CHAT_ID_RE = re.compile(r"[0-9a-f]{6}")


async def chat_exists(user_id: int, chat_id: str) -> bool:
    """Owner-scoped existence check for a chat id reference (todo 4981)."""
    if not isinstance(chat_id, str) or not _CHAT_ID_RE.fullmatch(chat_id):
        return False
    return await asyncio.to_thread(chat_repo.chat_exists, user_id, chat_id)


def derive_phase(text: Optional[str], skill: Optional[str] = None) -> Optional[str]:
    match = PHASE_PATTERN.search(text) if isinstance(text, str) else None
    if match:
        return match.group(1).lower()
    return skill if skill in {"design", "plan", "impl", "review", "deploy"} else None


def chat_phase(chat: Chat) -> Optional[str]:
    first_user = next((msg for msg in chat.messages if msg.role == "user"), None)
    return derive_phase(first_user.content if first_user else None, chat.skill)


def find_phase_worker(
    user_id: int,
    trace_id: Optional[str],
    phase: Optional[str],
    work_dir: Optional[str],
) -> Optional[dict]:
    """Find a phase worker sharing the trace; lookup failures and budgets fail open."""
    if not trace_id or not phase or not work_dir:
        return None
    try:
        from storage.database.base import statement_timeout

        with statement_timeout(PHASE_WORKER_STATEMENT_TIMEOUT_SECONDS):
            def eligible(chat: Chat, topic: Optional[str]) -> bool:
                return (
                    chat.role is None and chat.work_dir == work_dir
                    and chat_phase(chat) == phase
                    and not (topic and topic.endswith("-archived"))
                )

            row = chat_repo.find_phase_worker_row(
                user_id,
                trace_id,
                eligible,
                limit=PHASE_WORKER_MAX_ROWS,
                max_json_chars=PHASE_WORKER_MAX_JSON_CHARS,
            )
        if row is not None:
            return {
                "chat_id": row.chat.id,
                "phase": phase,
                "skill": row.chat.skill,
                "work_dir": row.chat.work_dir,
                "status": row.status,
                "updated_at": row.updated_at,
                "updated_at_unix": row.updated_at_unix,
            }
    except Exception as exc:
        logger.warning(
            "Phase-worker lookup failed for trace_id={} phase={}: {}",
            trace_id, phase, exc,
        )
    return None


def new_chat_id(user_id: int) -> str:
    """Allocate a collision-free chat_id for `user_id` (pre-check + retry)."""
    return generate_unique_id(
        lambda candidate: chat_repo.chat_id_exists(user_id, candidate),
        attempts=CHAT_ID_CREATE_ATTEMPTS,
    )


def _insert_generated_chat_sync(user_id: int, build_chat) -> Chat:
    """Allocate a chat_id, build the Chat DTO, and insert; retry on race.

    `build_chat(chat_id) -> Chat` must produce a complete create-time DTO for
    that id. Caller-supplied ids are not accepted here: every attempt mints a
    fresh id so a concurrent insert is recoverable rather than user-visible.
    """
    last_exc: Optional[ChatIdCollision] = None
    for _ in range(CHAT_ID_CREATE_ATTEMPTS):
        chat_id = new_chat_id(user_id)
        chat = build_chat(chat_id)
        try:
            return chat_repo._insert_chat_sync(user_id, chat)
        except ChatIdCollision as exc:
            last_exc = exc
            continue
    raise RuntimeError(
        f"Failed to create a unique chat after {CHAT_ID_CREATE_ATTEMPTS} attempts"
    ) from last_exc


async def insert_generated_chat(user_id: int, build_chat) -> Chat:
    """Async wrapper around allocate-and-insert with collision retry."""
    return await asyncio.to_thread(_insert_generated_chat_sync, user_id, build_chat)


async def create_unstarted_chat(
    user_id: int, *, skill: Optional[str] = None, trace_id: Optional[str] = None,
    work_dir: Optional[str] = None, backend: Optional[str] = None,
) -> Chat:
    """Create an idle, message-less chat for a caller that must bind it first.

    Nothing is appended and no worker is enqueued here: the row is only a
    persisted target until another transaction binds it as the delegated
    publisher (todo 5117).
    """
    timestamp = get_utc_iso8601_timestamp()

    def build(chat_id: str) -> Chat:
        return Chat(
            id=chat_id,
            create_time=timestamp,
            update_time=timestamp,
            messages=[],
            role=None,
            skill=skill,
            trace_id=trace_id,
            work_dir=work_dir,
            backend=backend,
            running=False,
        )

    return await insert_generated_chat(user_id, build)


async def create_chat(user_id: int, messages: List[Message], external_id: Optional[str] = None, chat_id: Optional[str] = None) -> Chat:
    """Create a chat row.

    - Caller-supplied `chat_id`: single insert attempt; ChatIdCollision propagates
      (HTTP layer maps it to 409).
    - Generated id (`chat_id is None`): allocate+insert retries up to
      CHAT_ID_CREATE_ATTEMPTS so a DB unique-constraint race is recoverable.
    """
    filtered = [msg for msg in messages if msg.role != 'system']
    timestamp = get_utc_iso8601_timestamp()

    if chat_id is not None:
        chat = Chat(
            id=chat_id,
            create_time=timestamp,
            update_time=timestamp,
            messages=filtered,
            external_id=external_id,
        )
        return await chat_repo.add_chat(user_id, chat)

    def build(chat_id: str) -> Chat:
        return Chat(
            id=chat_id,
            create_time=timestamp,
            update_time=timestamp,
            messages=filtered,
            external_id=external_id,
        )

    return await insert_generated_chat(user_id, build)


async def restart_manager_session(
    user_id: int, identity: str = GENERAL_MANAGER_IDENTITY,
) -> Chat:
    """Create a fresh Manager session of one identity with the bootstrap turn."""
    identity = validate_manager_identity(user_id, identity)
    timestamp = get_utc_iso8601_timestamp()
    skill = _manager_skill(identity)
    bootstrap_skill = skill or "manager"

    def build(chat_id: str) -> Chat:
        chat = Chat(
            id=chat_id, create_time=timestamp, update_time=timestamp,
            role="manager", manager_identity=identity, skill=skill, running=True,
            messages=[Message(
                id=generate_message_id(), role="user",
                content=f"load {bootstrap_skill} skill",
                timestamp=timestamp, unix_timestamp=get_unix_timestamp(),
            )],
        )
        return chat

    chat = await insert_generated_chat(user_id, build)
    chat_repo.release_role(user_id, "manager", except_chat_id=chat.id, identity=identity)
    tag_manager_chat(user_id, chat)
    send_chat_message(chat.id, user_id=user_id, role="manager")
    return chat


async def ensure_manager_session(user_id: int, identity: str) -> Chat:
    """Return the active Manager session for an identity, creating it if absent.

    A newly created session is empty and idle: ensure never enqueues a turn.
    Creating one releases only the same identity's previous active session.
    """
    identity = validate_manager_identity(user_id, identity)
    existing = await asyncio.to_thread(chat_repo.find_active_manager, user_id, identity)
    if existing is not None:
        return existing
    timestamp = get_utc_iso8601_timestamp()
    skill = _manager_skill(identity)

    def build(chat_id: str) -> Chat:
        return Chat(
            id=chat_id, create_time=timestamp, update_time=timestamp,
            role="manager", manager_identity=identity, skill=skill, running=False,
            messages=[],
        )

    chat = await insert_generated_chat(user_id, build)
    await asyncio.to_thread(
        chat_repo.release_role, user_id, "manager", except_chat_id=chat.id, identity=identity,
    )
    await asyncio.to_thread(tag_manager_chat, user_id, chat)
    return chat


def handoff_source_link(chat_id: str) -> str:
    return f"[会话 {chat_id}](chat://{chat_id})"


def attach_handoff_source(
    content: str, source_chat_id: Optional[str], *, after_prefix: bool = False,
) -> str:
    if not source_chat_id or f"chat://{source_chat_id}" in content:
        return content
    link = handoff_source_link(source_chat_id)
    if after_prefix and content.startswith("[") and "\n" in content:
        prefix_line, body = content.split("\n", 1)
        if prefix_line.endswith("]"):
            return f"{prefix_line}\n{link}\n\n{body}"
    return f"{link}\n\n{content}"


def dispatch_handoff_source(
    source_chat_id: Optional[str], *, force_new: bool, from_role: Optional[str], role: Optional[str],
) -> Optional[str]:
    """Return the source chat id when a fresh manager/leader chat restarts the same role."""
    if not force_new or not source_chat_id or from_role != role:
        return None
    if role not in ("manager", "leader"):
        return None
    return source_chat_id


async def handoff_manager_conversation(
    user_id: int, source_chat_id: Optional[str], target_identity: str, message: str,
) -> dict:
    """One-way handoff from the general Manager or a parent tag Manager to a tag Manager.

    The general Manager may hand off to any non-general tag; a tag Manager may
    only hand off to its direct child tag in the vocabulary parent hierarchy.
    Accepts interactive sources (web, Telegram, WeChat) but not routine chats.
    Creates or reuses the target identity's active session and delivers the
    summary as a user message there; the user's page does not switch.
    No todo/trace is created and nothing is sent back (todo 4959, 4967, 5079).
    """
    if not isinstance(message, str) or not message.strip():
        raise ManagerHandoffError("handoff message must not be empty")
    if not source_chat_id:
        raise ManagerHandoffError("source chat id is required (set $Y_CHAT_ID or pass --chat-id)")
    source = await chat_repo.get_chat(user_id, source_chat_id)
    if source is None:
        raise LookupError(f"source chat {source_chat_id!r} not found")
    source_identity = effective_manager_identity(source)
    if not source_identity:
        raise ManagerHandoffError("handoff source must be a Manager")
    if source.routine_id:
        raise ManagerHandoffError("handoff is not available from routine sessions")
    if target_identity == GENERAL_MANAGER_IDENTITY:
        raise ManagerHandoffError("handoff target must be a tag identity")
    target_identity = validate_manager_identity(user_id, target_identity)
    if source_identity != GENERAL_MANAGER_IDENTITY:
        from storage.service import tag as tag_service

        if tag_service.vocabulary_parent_tag(user_id, target_identity) != source_identity:
            raise ManagerHandoffError(
                f"tag Manager {source_identity!r} may only hand off to its direct child tag Manager"
            )
    target = await ensure_manager_session(user_id, target_identity)
    message = attach_handoff_source(message, source.id)
    delivered = await deliver_user_message(user_id, target, message, source="handoff")
    return {"from_chat_id": source.id, "to_chat_id": delivered.id}


async def get_chat_by_id(chat_id: str) -> Optional[Chat]:
    """Get chat by ID without user_id filter (for worker use)."""
    return await chat_repo.get_chat_by_id(chat_id)


def get_chat_by_id_sync(chat_id: str) -> Optional[Chat]:
    """Get chat by ID (sync, for worker use)."""
    from storage.repository.chat import _get_chat_by_id_sync
    return _get_chat_by_id_sync(chat_id)


async def append_message(chat_id: str, message: Message) -> Chat:
    """Append a single message to a chat."""
    chat = await chat_repo.get_chat_by_id(chat_id)
    if not chat:
        raise ValueError(f"Chat with id {chat_id} not found")
    chat.messages.append(message)
    return await chat_repo.save_chat_by_id(chat)


def _replay_identity(message: Message):
    """Replay key for stream events: event uuid plus tool_call_id.

    Claude Code reuses one user-event uuid across every tool_result in that
    event (`_convert_user_tool_results`), so id alone would drop legitimate
    sibling results. Absence of id is never treated as a replay.
    """
    if not message.id:
        return None
    return (message.id, message.tool_call_id)


def append_message_sync(chat_id: str, message: Message, *, user_id: int = None) -> Chat:
    """Append a single stream message to a chat (sync, for worker callbacks).

    Read, replay-dedup and write happen inside one row lock: the unlocked
    read/dedup/save this used to do could drop a user message accepted between
    its read and its save, and could admit a replayed event twice when two
    stream writes interleaved.
    """
    from storage.repository.chat import mutate_chat_locked

    def mutate(chat):
        incoming = _replay_identity(message)
        if incoming is not None and any(
                _replay_identity(existing) == incoming for existing in chat.messages):
            logger.warning(
                "skip duplicate message id: chat_id={} message_id={} tool_call_id={}",
                chat_id, message.id, message.tool_call_id,
            )
            return
        chat.messages.append(message)

    chat, _ = mutate_chat_locked(chat_id, mutate, user_id=user_id)
    if not chat:
        raise ValueError(f"Chat with id {chat_id} not found")
    return chat


def apply_message_patch_sync(chat_id: str, patch: dict, *, user_id: int = None) -> None:
    """Carry per-message field updates onto the current row under its lock.

    Turn-end hooks (image consolidation, Telegram delivery bookkeeping) mutate a
    few fields on this turn's own messages. Saving their whole snapshot back
    would erase a user message accepted since the hook read it, which on the
    closeout path is exactly the message the closeout just decided to answer.
    """
    from storage.repository.chat import mutate_chat_locked

    if not patch:
        return

    def mutate(chat):
        by_id = {m.id: m for m in chat.messages if m.id}
        for message_id, fields in patch.items():
            target = by_id.get(message_id)
            if target is None:
                continue
            for name, value in fields.items():
                setattr(target, name, value)

    mutate_chat_locked(chat_id, mutate, user_id=user_id)


def save_messages_sync(chat_id: str, messages: List[Message]) -> Chat:
    """Replace all messages in a chat (sync). Used to persist in-place mutations like tool_call statuses."""
    from storage.repository.chat import _get_chat_by_id_sync, _save_chat_by_id_sync
    chat = _get_chat_by_id_sync(chat_id)
    if not chat:
        raise ValueError(f"Chat with id {chat_id} not found")
    chat.messages = messages
    return _save_chat_by_id_sync(chat)


def validate_dispatch_target(chat, *, role=None, force_new=False):
    if (chat and chat.role == "manager") or (not chat and role == "manager" and not force_new):
        raise ValueError("Root role 'manager' does not accept notify callbacks. Use --new to start a fresh manager session.")


def self_dispatch_error(chat, from_chat_id) -> Optional[str]:
    """Reject a callback sent by a running chat to itself (todo 4810).

    Only a running chat would echo the dispatch back into its own live turn;
    an idle self-send stays allowed for the deploy-time deferred wake-up.
    """
    if getattr(chat, "running", False) and from_chat_id == chat.id:
        return (
            f"self-dispatch rejected: chat '{chat.id}' is running and cannot send a "
            "dispatch to itself. Use the dispatch prefix's from_chat (exported as "
            "$Y_FROM_CHAT) as --chat-id instead of your own chat id."
        )
    return None


def dispatch_content(content: str, to_chat_id: str, *, trace_id=None, from_role=None,
                     role=None, from_chat_id=None) -> str:
    fields = (("trace", trace_id), ("from", from_role), ("to", role),
              ("from_chat", from_chat_id), ("to_chat", to_chat_id))
    return f"[{' '.join(f'{key}:{value}' for key, value in fields if value)}]\n{content}"


@dataclass
class DispatchAcceptance:
    """Outcome of accepting a body into a chat, before the worker is enqueued.

    `already_running` is what decides whether a worker invocation is owed: a
    running chat picks the append up through its own steer polling. A durable
    sender (todo 3493) persists that decision between the accept and the
    broker send, so a crash in between can be retried without guessing.
    """

    chat: Chat
    already_running: bool


def _dispatch_body(chat: Chat, content: str, *, from_chat_id, from_role, kwargs) -> str:
    """Validate the dispatch target and build the trace-prefixed body."""
    validate_dispatch_target(chat)
    trace_id = kwargs.get("trace_id")
    if trace_id and chat.trace_id and trace_id != chat.trace_id:
        raise ValueError("Chat trace_id mismatch")
    return dispatch_content(content, chat.id, trace_id=trace_id, from_role=from_role,
                            role=chat.role, from_chat_id=from_chat_id)


async def deliver_dispatch(user_id: int, chat: Chat, content: str, *, from_chat_id=None,
                           from_role=None, **kwargs) -> Chat:
    return await deliver_user_message(
        user_id, chat,
        _dispatch_body(chat, content, from_chat_id=from_chat_id, from_role=from_role,
                       kwargs=kwargs),
        **kwargs,
    )


async def accept_dispatch(user_id: int, chat: Chat, content: str, *, from_chat_id=None,
                          from_role=None, **kwargs) -> DispatchAcceptance:
    """The accept half of `deliver_dispatch`, for a sender that owes the worker
    enqueue separately (durable grant wakeups, todo 3493)."""
    return await accept_user_message(
        user_id, chat,
        _dispatch_body(chat, content, from_chat_id=from_chat_id, from_role=from_role,
                       kwargs=kwargs),
        **kwargs,
    )


async def accept_user_message(
    user_id: int,
    chat: Chat,
    content: str,
    *,
    human_reply: bool = False,
    images: Optional[List[str]] = None,
    files: Optional[List[str]] = None,
    voice: Optional[Dict] = None,
    reasoning_effort: Optional[str] = None,
    source: Optional[str] = None,
    event_id: Optional[str] = None,
    session=None,
    decision_time=None,
    trace_id: Optional[str] = None,
    role: Optional[str] = None,
    skill: Optional[str] = None,
    **_ignored,
) -> DispatchAcceptance:
    """Append `content` into `chat` without enqueueing the worker.

    The accept half of `deliver_user_message`; the enqueue half is
    `enqueue_chat_run`. Splitting them lets a durable sender persist what it
    owes between the two, while every ordinary caller keeps using the combined
    primitive. `_ignored` swallows the enqueue-only keywords so both halves can
    be handed the same kwargs.

    `event_id` makes the append idempotent for a retried server-side event and
    is the message id, so a redelivery finds it already present.
    """
    from storage.service import vm_config as vm_service

    vm_service.ensure_chat_dispatch_allowed(getattr(chat, "execution_target", None))
    current_limit, pending_limit = resume_gate.limit_bounds(
        user_id, chat, _ignored.get("bot_name"), _ignored.get("bot_tier"),
    )
    gate_limit = resume_gate.pick_limit(current_limit, pending_limit, chat.prompt_tokens())
    msg_content = maybe_append_handoff_reminder(chat, content, limit=gate_limit)
    msg_dict = {
        "role": "user",
        "content": msg_content,
        "timestamp": get_utc_iso8601_timestamp(),
        "unix_timestamp": get_unix_timestamp(),
        "id": f"msg_evt_{event_id}" if event_id else generate_message_id(),
    }
    if images:
        msg_dict["images"] = images
    if files:
        msg_dict["files"] = files
    if voice:
        msg_dict["voice"] = voice
    if reasoning_effort is not None:
        msg_dict["reasoning_effort"] = reasoning_effort
    if source is not None:
        msg_dict["source"] = source
    user_msg = Message.from_dict(msg_dict)

    try:
        chat, already_running = chat_repo.accept_or_start_chat(
            user_id, chat.id, message=user_msg, human_reply=human_reply,
            trace_id=trace_id, role=role, skill=skill,
            event_id=event_id, session=session,
            current_limit=current_limit, pending_limit=pending_limit,
            decision_time=decision_time,
        )
    except resume_gate.ChatReadOnly as exc:
        if exc.reason == resume_gate.CONTEXT_LIMIT_REASON:
            exc.handoff = resume_gate.build_handoff(user_id, chat)
        raise
    if session is None:
        clear_attention_on_reply(user_id, chat.id)
        # Outside the durable sender's transaction: the notice claims a marker
        # on the chat row under its own lock and sends through the gateway. A
        # durable sender (WeChat inbound) runs it after its own commit instead.
        maybe_notice_handoff_crossing(
            user_id, chat, current_limit, pending_limit, user_facing=human_reply,
        )
    else:
        chat_repo.clear_chat_attention(user_id, chat.id, session=session)
    return DispatchAcceptance(chat=chat, already_running=already_running)


def _handoff_notice_text(user_id: int, chat: Chat, tokens: int, limit: int) -> str:
    """Owner DM for the first accepted message at 85% of the resume gate."""
    from storage.service import notice_text
    from storage.service import user_preference as user_pref_service

    handoff = resume_gate.build_handoff(user_id, chat)
    trace = f" (trace {chat.trace_id})" if chat.trace_id else ""
    return notice_text.notice(
        "handoff", user_pref_service.resolve_trace_language(user_id, chat.trace_id),
        chat_id=chat.id, trace=trace, percent=f"{tokens / limit:.0%}",
        limit=f"{limit:,}", tokens=f"{tokens:,}", command=handoff["command"],
    )


def maybe_notice_handoff_crossing(
    user_id: int, chat: Chat, current_limit=None, pending_limit=None, *, user_facing: bool,
) -> None:
    """Send one gateway notice when a user-facing chat first nears its gate.

    The refusal itself is returned to the sender (an agent); a human send on
    Telegram, WeChat or the web gets the channel's read-only notice instead, so
    this notices the owner while a handoff can still be made. The marker is
    claimed under the chat's row lock, so concurrent sends cannot deliver a
    duplicate; an undeliverable notice releases the claim for the next accepted
    send (plan-4648 P4).

    `current_limit` / `pending_limit` are the accept path's already-resolved
    gate bounds. Omitted (the WeChat post-commit call), they are resolved here.
    """
    if current_limit is None and pending_limit is None:
        current_limit, pending_limit = resume_gate.limit_bounds(user_id, chat)
    # Module Managers stay web-only: no gateway notice even on a human send.
    if chat.role == "manager" and not chat_repo.is_general_manager(chat):
        return
    if not (user_facing or chat.role in HANDOFF_NOTICE_ROLES):
        return
    if chat.handoff_notified_at:
        return
    tokens = context_prompt_tokens(chat)
    limit = resume_gate.pick_limit(current_limit, pending_limit, chat.prompt_tokens())
    if tokens is None or limit is None or tokens < limit * CONTEXT_HANDOFF_NOTICE_RATIO:
        return

    def claim(target: Chat):
        if target.handoff_notified_at:
            return None
        target.handoff_notified_at = get_utc_iso8601_timestamp()
        return target.handoff_notified_at

    try:
        _, stamp = chat_repo.mutate_chat_locked(chat.id, claim, user_id=user_id)
    except Exception:
        logger.exception("handoff notice claim failed chat {}", chat.id)
        return
    if not stamp:
        return
    from storage.service import gateway as gateway_service

    try:
        result = gateway_service.send(
            user_id,
            _handoff_notice_text(user_id, chat, tokens, limit),
            message_type="context_handoff",
        )
    except Exception:
        logger.exception("handoff notice send failed chat {}", chat.id)
        result = None
    if result is not None and result.ok:
        logger.info(
            "handoff notice sent chat {} at {:,}/{:,} tokens", chat.id, tokens, limit,
        )
        return

    def release(target: Chat):
        if target.handoff_notified_at == stamp:
            target.handoff_notified_at = None
        return None

    try:
        chat_repo.mutate_chat_locked(chat.id, release, user_id=user_id)
    except Exception:
        logger.exception("handoff notice claim release failed chat {}", chat.id)
    logger.warning(
        "handoff notice undelivered chat {} at {:,}/{:,} tokens", chat.id, tokens, limit,
    )


def enqueue_chat_run(
    chat: Chat,
    *,
    user_id: Optional[int] = None,
    bot_name: Optional[str] = None,
    bot_tier: Optional[str] = None,
    vm_name: Optional[str] = None,
    work_dir: Optional[str] = None,
    post_hooks: Optional[list] = None,
    trace_id: Optional[str] = None,
    role: Optional[str] = None,
    skill: Optional[str] = None,
    **_ignored,
) -> None:
    """Hand the accepted chat to the worker (SQS in prod, Celery locally).

    The chat's reserved `run_seq` rides along so the worker entry can refuse a
    duplicate delivery of this same reservation. Unknown keyword arguments are
    a stale caller contract and are ignored with a log (the launch backend is
    `chat.backend` now, never a queue field).
    """
    if _ignored:
        logger.info("Ignoring stale enqueue_chat_run kwargs {} for chat {}", sorted(_ignored), chat.id)
    send_chat_message(
        chat.id,
        run_seq=chat.run_seq,
        bot_name=bot_name,
        bot_tier=bot_tier,
        user_id=user_id,
        vm_name=vm_name,
        work_dir=work_dir,
        post_hooks=post_hooks,
        trace_id=trace_id,
        role=role,
        skill=skill,
    )


async def deliver_bound_dispatch(
    user_id: int,
    chat: Chat,
    content: str,
    *,
    trace_id: Optional[str],
    from_chat_id: Optional[str],
    from_role: Optional[str],
    event_id: Optional[str] = None,
    bot_name: Optional[str] = None,
    bot_tier: Optional[str] = None,
    work_dir: Optional[str] = None,
    skill: Optional[str] = None,
) -> DispatchAcceptance:
    """Accept the dispatch body into an already-bound chat and enqueue its run.

    The accept half happens after the caller's binding committed. `event_id`
    keeps a lost-response retry from appending or reserving a second run, and
    the unclaimed `run_seq` reservation is what makes a failed broker send
    recoverable: a retry enqueues only while that reservation is still owed.
    """
    message_id = f"msg_evt_{event_id}" if event_id else None
    current = await get_chat(user_id, chat.id)
    if current is None:
        raise ValueError(f"Chat with id {chat.id} not found")
    already_accepted = message_id is not None and any(
        existing.id == message_id for existing in current.messages
    )
    if not already_accepted:
        acceptance = await accept_dispatch(
            user_id, current, content, from_chat_id=from_chat_id, from_role=from_role,
            trace_id=trace_id, event_id=event_id,
        )
        current = acceptance.chat
    # An unclaimed reservation (`run_seq` ahead of `run_claimed_seq`) still
    # owes a broker send even when a previous attempt accepted the message.
    if (current.run_seq or 0) > (current.run_claimed_seq or 0):
        enqueue_chat_run(
            current, user_id=user_id, bot_name=bot_name, bot_tier=bot_tier,
            work_dir=work_dir, trace_id=trace_id, skill=skill,
        )
    return DispatchAcceptance(chat=current, already_running=current.running)


async def deliver_user_message(
    user_id: int,
    chat: Chat,
    content: str,
    *,
    human_reply: bool = False,
    images: Optional[List[str]] = None,
    files: Optional[List[str]] = None,
    voice: Optional[Dict] = None,
    reasoning_effort: Optional[str] = None,
    source: Optional[str] = None,
    bot_name: Optional[str] = None,
    bot_tier: Optional[str] = None,
    vm_name: Optional[str] = None,
    work_dir: Optional[str] = None,
    post_hooks: Optional[list] = None,
    trace_id: Optional[str] = None,
    role: Optional[str] = None,
    skill: Optional[str] = None,
    event_id: Optional[str] = None,
) -> Chat:
    """Append `content` as a user message into `chat` and ensure it gets run.

    The single accept-body primitive shared by every existing-chat inbound
    write site (API send/message, Telegram routed message / DM steer / DM
    append): builds the message (with the handoff reminder folded in), saves
    the chat exactly once, clears attention, and enqueues the worker only when
    the chat wasn't already running (a running worker picks up the append via
    its own steer polling instead). `reasoning_effort` must already be
    validated/normalized by the caller; this raises no HTTP-shaped errors.
    """
    acceptance = await accept_user_message(
        user_id, chat, content, human_reply=human_reply, images=images, files=files,
        voice=voice, reasoning_effort=reasoning_effort, source=source, event_id=event_id,
        trace_id=trace_id, role=role, skill=skill, bot_name=bot_name, bot_tier=bot_tier,
    )
    if not acceptance.already_running:
        enqueue_chat_run(
            acceptance.chat, user_id=user_id, bot_name=bot_name, bot_tier=bot_tier,
            vm_name=vm_name, work_dir=work_dir, post_hooks=post_hooks,
            trace_id=trace_id, role=role, skill=skill,
        )
    return acceptance.chat


async def create_share(user_id: int, chat_id: str, message_id: str = None, password_hash: Optional[str] = None) -> str:
    """Create a shared copy of a chat under the default user.

    Returns the share ID (which is the chat_id of the shared copy).
    Deduplicates: if a share already exists for the same origin_chat_id + origin_message_id, returns existing ID.
    If password_hash is provided, overwrites any existing share password. Passing None leaves it unchanged.
    """
    from storage.service.user import get_default_user_id

    chat = await chat_repo.get_chat(user_id, chat_id)
    if not chat:
        raise ValueError(f"Chat with id {chat_id} not found")

    default_user_id = get_default_user_id()

    # Check for existing share (dedup) via indexed origin_chat_id column
    existing = await chat_repo.find_chat_by_origin(default_user_id, chat_id)
    for e in existing:
        if e.origin_message_id == message_id:
            if password_hash is not None:
                chat_repo.set_share_password_hash(default_user_id, e.id, password_hash)
            return e.id

    # Create shared copy under the default user (share_id competes only in that namespace)
    timestamp = get_utc_iso8601_timestamp()
    messages = chat.messages
    if message_id:
        messages = build_message_path(messages, message_id)

    def build(share_id: str) -> Chat:
        return Chat(
            id=share_id,
            create_time=timestamp,
            update_time=timestamp,
            messages=messages,
            origin_chat_id=chat_id,
            origin_message_id=message_id,
        )

    shared_chat = await insert_generated_chat(default_user_id, build)
    if password_hash is not None:
        chat_repo.set_share_password_hash(default_user_id, shared_chat.id, password_hash)
    return shared_chat.id


def _get_sqs_client():
    region = os.environ.get("AWS_REGION", "us-east-1")
    endpoint_url = os.environ.get("SQS_ENDPOINT_URL")
    kwargs = {"region_name": region}
    if endpoint_url:
        kwargs["endpoint_url"] = endpoint_url
    import boto3

    return boto3.client("sqs", **kwargs)


def _get_celery_app():
    """Create a minimal Celery app for dispatching tasks via filesystem broker."""
    from celery import Celery
    from storage.celery_config import BROKER_URL, BROKER_TRANSPORT_OPTIONS, RESULT_BACKEND

    app = Celery("api")
    app.conf.update(
        broker_url=BROKER_URL,
        broker_transport_options=BROKER_TRANSPORT_OPTIONS,
        result_backend=RESULT_BACKEND,
        task_serializer="json",
        accept_content=["json"],
        result_serializer="json",
    )
    return app


def send_chat_message(chat_id: str, bot_name: str = None, bot_tier: str = None, user_id: int = None, vm_name: str = None, work_dir: str = None, post_hooks: list = None, trace_id: str = None, role: str = None, skill: str = None, run_seq: int = None):
    """Send a message to trigger the worker for a chat.

    Uses SQS when SQS_QUEUE_URL is set (production/Lambda).
    Falls back to Celery with filesystem broker for local dev.
    """
    payload = {"chat_id": chat_id}
    if bot_name:
        payload["bot_name"] = bot_name
    if bot_tier:
        payload["bot_tier"] = bot_tier
    if user_id is not None:
        payload["user_id"] = user_id
    if vm_name:
        payload["vm_name"] = vm_name
    if work_dir:
        payload["work_dir"] = work_dir
    if post_hooks:
        payload["post_hooks"] = post_hooks
    if trace_id:
        payload["trace_id"] = trace_id
    if role:
        payload["role"] = role
        payload["topic"] = role
    if skill:
        payload["skill"] = skill
    if run_seq:
        payload["run_seq"] = run_seq

    queue_url = os.environ.get("SQS_QUEUE_URL")
    if queue_url:
        client = _get_sqs_client()
        client.send_message(
            QueueUrl=queue_url,
            MessageBody=json.dumps(payload),
        )
        return

    app = _get_celery_app()
    app.send_task("worker.tasks.process_chat", args=[chat_id], kwargs={"bot_name": bot_name, "bot_tier": bot_tier, "user_id": user_id, "vm_name": vm_name, "work_dir": work_dir, "post_hooks": post_hooks, "trace_id": trace_id, "role": role, "topic": role, "skill": skill, "run_seq": run_seq})


async def delete_chat(user_id: int, chat_id: str) -> bool:
    deleted = await chat_repo.delete_chat(user_id, chat_id)
    if deleted:
        from storage.service import tag as tag_service
        tag_service.delete_for_entity(user_id, "chat", chat_id)
    return deleted


def _resolve_chats_for_tag(user_id: int, entity_ids: List[str]):
    """Batch hydration resolver for y tag get (v65 chat sidebar fields)."""
    return chat_repo.find_tag_rows_by_ids(user_id, entity_ids)


from storage.service.tag import register_resolver  # noqa: E402
register_resolver("chat", _resolve_chats_for_tag)


def mark_chat_needs_attention(user_id: int, chat_id: str) -> None:
    """Explicit blocked-on-Roy signal, set by a running session (`y chat attention`).

    user_id scopes the write to the authenticated owner: public chat ids are
    only unique per user, so chat_id alone cannot select the right row.
    """
    from storage.repository.chat import set_chat_attention
    set_chat_attention(user_id, chat_id, True)


def clear_chat_needs_attention(user_id: int, chat_id: str) -> None:
    """Explicit unblock, set by a running session (`y chat attention --clear`)."""
    from storage.repository.chat import set_chat_attention
    set_chat_attention(user_id, chat_id, False)


def clear_attention_on_reply(user_id: int, chat_id: str) -> None:
    """Clear needs_attention when a user message is accepted into a chat.

    Replying resolves whatever the chat was waiting on, whether the reply
    lands on an idle chat or steers a running one.
    """
    from storage.repository.chat import clear_chat_attention
    clear_chat_attention(user_id, chat_id)


async def generate_share_html(chat_id: str) -> str:
    home = os.path.expanduser(os.getenv("Y_AGENT_HOME", "~/.y-agent"))
    tmp_dir = os.path.join(home, "tmp")
    chat = await chat_repo.get_chat_by_id(chat_id)
    if not chat:
        raise ValueError(f"Chat with id {chat_id} not found")

    # Generate table of contents
    toc_content = '<div class="toc">\n<h3>Table of Contents</h3>\n<ul>\n'

    # Generate markdown content with anchors for TOC
    md_content = f'<div class="content-wrapper">\n\n# Chat {chat_id}\n\n'

    msg_index = 0
    for msg in chat.messages:
        if msg.role == 'system':
            continue

        msg_index += 1
        msg_id = f"msg-{msg_index}"

        header = msg.role.capitalize()
        if msg.model or msg.provider:
            model_info = []
            if msg.model:
                model_info.append(msg.model)
            if msg.provider:
                model_info.append(f"via {msg.provider}")
            header += f" <span class='model-info'>({' '.join(model_info)})</span>"

        message_preview = msg.content[:20] + "..." if len(msg.content) > 20 else msg.content
        toc_content += f'<li><a href="#{msg_id}">{msg.role.capitalize()}: {message_preview}</a></li>\n'

        content = msg.content
        section_content = content

        import re
        webpage_sections = re.findall(r'\[webpage (\d+) begin\](.*?)\[webpage \1 end\]', content, re.DOTALL)

        if webpage_sections:
            toc_content += '<ul>\n'
            for section_num, section_text in webpage_sections:
                section_lines = section_text.strip().split('\n')
                section_title = section_lines[0].strip() if section_lines else f"Section {section_num}"

                section_id = f"{msg_id}-section-{section_num}"
                toc_content += f'<li><a href="#{section_id}">{section_title}</a></li>\n'

                section_replacement = f'<details id="{section_id}">\n<summary>{section_title}</summary>\n<div class="webpage-section">\n\n{section_text}\n\n</div></details>'
                section_content = section_content.replace(f'[webpage {section_num} begin]{section_text}[webpage {section_num} end]', section_replacement)

            toc_content += '</ul>\n'

        md_content += f'<h2 id="{msg_id}">{header}</h2>\n\n'

        if msg.reasoning_content:
            md_content += f'<details><summary>Reasoning</summary><div class="reasoning-content">\n\n{msg.reasoning_content}\n\n</div></details>\n\n'

        md_content += f"{section_content}\n\n"
        md_content += f"*{msg.timestamp}*\n\n---\n\n"

    md_content += '</div>\n'
    toc_content += '</ul>\n</div>\n'

    os.makedirs(tmp_dir, exist_ok=True)

    md_file = os.path.join(tmp_dir, f"{chat_id}.md")
    html_file = os.path.join(tmp_dir, f"{chat_id}.html")
    temp_html = os.path.join(tmp_dir, f"{chat_id}_temp.html")

    with open(md_file, "w", encoding="utf-8") as f:
        f.write(md_content)

    css = '''
<style>
body {
    max-width: 1200px;
    margin: 0 auto;
    padding: 2rem;
    font-family: system-ui, -apple-system, sans-serif;
    line-height: 1.6;
    position: relative;
}
.content-wrapper {
    max-width: 800px;
    margin: 0 auto;
    margin-left: 220px;
}
.toc {
    width: 180px;
    position: fixed;
    left: 20px;
    top: 2rem;
    max-height: calc(100vh - 4rem);
    overflow-y: auto;
    padding: 1rem;
    background: #f8fafc;
    border: 1px solid #e2e8f0;
    border-radius: 0.5rem;
    box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.1);
}
.toc h3 { margin-top: 0; padding-bottom: 0.5rem; border-bottom: 1px solid #e2e8f0; }
.toc ul { list-style-type: none; padding-left: 0.5rem; margin-top: 0.5rem; }
.toc li { margin-bottom: 0.5rem; font-size: 0.875rem; }
.toc ul ul { margin-top: 0; padding-left: 1rem; }
.toc ul ul li { margin-bottom: 0.25rem; font-size: 0.8125rem; }
.toc a { color: #4b5563; text-decoration: none; display: block; padding: 0.25rem 0.5rem; border-radius: 0.25rem; }
.toc a:hover { color: #2563eb; background: #f1f5f9; }
h1 { border-bottom: 2px solid #eee; padding-bottom: 0.5rem; }
h2 { margin-top: 2rem; color: #2563eb; scroll-margin-top: 2rem; }
h3 { color: #4b5563; }
sup { color: #6b7280; }
hr { margin: 2rem 0; border: 0; border-top: 1px solid #eee; }
.references { background: #f9fafb; padding: 1rem; border-radius: 0.5rem; }
.images { margin: 1rem 0; }
details { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 0.5rem; margin: 1rem 0; padding: 0.5rem; }
summary { cursor: pointer; font-weight: 500; color: #4b5563; }
details[open] summary { margin-bottom: 1rem; border-bottom: 1px solid #e2e8f0; padding-bottom: 0.5rem; }
.reasoning-content, .webpage-section { padding: 0.5rem; color: #4b5563; }
.webpage-section { margin-top: 0.5rem; margin-bottom: 0.5rem; }
.model-info { font-size: 0.875rem; font-weight: normal; color: #6b7280; }
code { background: #f1f5f9; border-radius: 0.25rem; padding: 0.2rem 0.4rem; font-size: 0.875rem; }
pre { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 0.5rem; padding: 1rem; overflow-x: auto; margin: 1rem 0; }
@media (max-width: 1024px) {
    body { display: block; }
    .content-wrapper { max-width: 100%; margin: 0 auto; margin-left: 0; }
    .toc { position: relative; width: auto; max-width: 800px; margin: 0 auto 2rem auto; left: auto; top: auto; }
}
</style>
'''

    css_file = os.path.join(tmp_dir, f"{chat_id}.css")
    with open(css_file, "w", encoding="utf-8") as f:
        f.write(css)

    pandoc_cmd = 'pandoc'
    if IS_WINDOWS:
        pandoc_cmd = os.path.expanduser('~/AppData/Local/Pandoc/pandoc')

    os.system(f'{pandoc_cmd} "{md_file}" -o "{temp_html}" -s --metadata title="{chat_id}" --metadata charset="UTF-8" --include-in-header="{css_file}"')

    with open(temp_html, 'r', encoding='utf-8') as f:
        pandoc_html = f.read()

    import re
    body_content = re.search(r'<body>(.*?)</body>', pandoc_html, re.DOTALL)
    content_html = body_content.group(1) if body_content else pandoc_html

    final_html = f'''<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <title>{chat_id}</title>
    {css}
</head>
<body>
    {toc_content}
    <div class="content-wrapper">
        {content_html}
    </div>
</body>
</html>
'''

    with open(html_file, 'w', encoding='utf-8') as f:
        f.write(final_html)

    os.remove(css_file)
    os.remove(md_file)
    os.remove(temp_html)

    return html_file
