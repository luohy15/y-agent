"""Publication-ownership service (todo 3493).

Everything that can be decided without the slot's row lock happens here:
canonical project identity, bounded request fields, and validating that the
supplied trace/chat attribution really refers to this account's persisted
sessions. Everything that depends on current slot state -- generation, claim
identity, owner session, evidence required to displace a publisher -- stays in
the repository's locked transaction.

Attribution, not authentication: the API credential identifies the account, and
trace/chat ids say which of that account's sessions acted. They are validated
against persisted rows, so they cannot be invented, but they are not per-session
cryptographic identities.
"""

import hashlib
import re
from typing import List, Optional, Tuple

from loguru import logger

from storage.dto.dev_release import DevRelease, DevReleaseWaiter
from storage.project_key import ProjectKeyError, normalize_project_key
from storage.repository import chat as chat_repo
from storage.repository import dev_release as release_repo
from storage.repository import user as user_repo
from storage.repository.dev_release import (  # noqa: F401 - re-exported for callers
    DevReleaseConflict, DevReleaseDenied, DevReleaseError, DevReleaseInvalid,
)
from storage.util import get_unix_timestamp

MAX_ID_LENGTH = 64
MAX_TARGET_LENGTH = 200
MAX_EVIDENCE_LENGTH = 500
MAX_DISPATCH_PROMPT_LENGTH = 8000
MAX_WORK_DIR_LENGTH = 500
MAX_LIST_LIMIT = 200
MAX_TODO_IDS = 20

# Same-coordinate grant wakeups sent within this window are collapsed into one
# notification; a new candidate, target, authorization or chat still wakes up.
GRANT_DEDUPE_WINDOW_SECONDS = 180

ROLES = ("owner", "publisher")
_SHA = re.compile(r"^[0-9a-fA-F]{7,64}$")


def _text(value: Optional[str], field: str, max_length: int, *, required: bool = True) -> Optional[str]:
    text = (value or "").strip()
    if not text:
        if required:
            raise DevReleaseInvalid(f"{field} is required")
        return None
    if len(text) > max_length:
        raise DevReleaseInvalid(f"{field} must be at most {max_length} characters")
    return text


def resolve_project_key(project: str) -> str:
    try:
        return normalize_project_key(project)
    except ProjectKeyError as exc:
        raise DevReleaseInvalid(str(exc)) from exc


def actor_user_id(user_id: int, actor: Optional[str] = None) -> str:
    """Public id of the authenticated account, used for attribution and for
    filtering transition history to the entries an account itself wrote.

    A caller that already resolved it (the controller needs it for the
    response projection) passes it back in rather than paying a second lookup.
    """
    if actor:
        return actor
    user = user_repo.get_user_by_id(user_id)
    if user is None:
        raise DevReleaseInvalid("unknown account")
    return user.user_id


def _validate_session(user_id: int, trace_id: str, chat_id: str) -> None:
    """The chat must be a persisted chat of this account inside that trace."""
    chats = chat_repo.find_chats_by_trace_id(user_id, trace_id)
    if not chats:
        raise DevReleaseInvalid(f"todo {trace_id!r} has no chats for this account")
    if chat_id not in {c.chat_id for c in chats}:
        raise DevReleaseInvalid(f"chat {chat_id!r} does not participate on todo {trace_id!r}")


def _validate_chat(user_id: int, chat_id: str) -> None:
    """A delegated publisher chat is validated for ownership only: execution may
    legitimately be delegated to a session outside the owner's trace."""
    if chat_repo.get_chat_meta(user_id, chat_id) is None:
        raise DevReleaseInvalid(f"chat {chat_id!r} does not belong to this account")


def _generation(value: Optional[int]) -> int:
    if value is None:
        raise DevReleaseInvalid("expected_generation is required")
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise DevReleaseInvalid("expected_generation must be a non-negative integer")
    return value


def _request_id(value: Optional[str]) -> str:
    return _text(value, "request_id", MAX_ID_LENGTH)


def get_slot(project: str) -> DevRelease:
    return release_repo.get_slot(resolve_project_key(project))


def list_active(limit: int = 50) -> List[DevRelease]:
    limit = max(1, min(int(limit), MAX_LIST_LIMIT))
    return release_repo.list_active(limit)


def claim(user_id: int, *, project: str, trace_id: str, chat_id: str,
          expected_generation: int, request_id: str,
          target: Optional[str] = None,
          actor: Optional[str] = None) -> Tuple[DevRelease, bool]:
    project_key = resolve_project_key(project)
    trace_id = _text(trace_id, "trace_id", MAX_ID_LENGTH)
    chat_id = _text(chat_id, "chat_id", MAX_ID_LENGTH)
    target = _text(target, "target", MAX_TARGET_LENGTH, required=False)
    _validate_session(user_id, trace_id, chat_id)
    return release_repo.claim(
        project_key=project_key, user_id=user_id, actor_user_id=actor_user_id(user_id, actor),
        request_id=_request_id(request_id), expected_generation=_generation(expected_generation),
        owner_trace_id=trace_id, owner_chat_id=chat_id, target=target,
    )


def release(user_id: int, *, project: str, trace_id: str, chat_id: str,
            expected_generation: int, claim_id: str, request_id: str,
            outcome_reference: str, quiescence_evidence: str,
            actor: Optional[str] = None) -> Tuple[DevRelease, bool]:
    project_key = resolve_project_key(project)
    trace_id = _text(trace_id, "trace_id", MAX_ID_LENGTH)
    chat_id = _text(chat_id, "chat_id", MAX_ID_LENGTH)
    _validate_session(user_id, trace_id, chat_id)
    return release_repo.release(
        project_key=project_key, user_id=user_id, actor_user_id=actor_user_id(user_id, actor),
        request_id=_request_id(request_id), expected_generation=_generation(expected_generation),
        claim_id=_text(claim_id, "claim_id", MAX_ID_LENGTH),
        trace_id=trace_id, chat_id=chat_id,
        # Release is never inferred from age, process exit or a finished chat:
        # the caller must name the terminal outcome and attest quiescence.
        outcome_reference=_text(outcome_reference, "outcome_reference", MAX_EVIDENCE_LENGTH),
        quiescence_evidence=_text(quiescence_evidence, "quiescence_evidence", MAX_EVIDENCE_LENGTH),
    )


def handoff(user_id: int, *, project: str, trace_id: str, chat_id: str,
            expected_generation: int, claim_id: str, request_id: str,
            new_owner_chat_id: str,
            actor: Optional[str] = None) -> Tuple[DevRelease, bool]:
    project_key = resolve_project_key(project)
    trace_id = _text(trace_id, "trace_id", MAX_ID_LENGTH)
    chat_id = _text(chat_id, "chat_id", MAX_ID_LENGTH)
    new_owner_chat_id = _text(new_owner_chat_id, "new_owner_chat_id", MAX_ID_LENGTH)
    _validate_session(user_id, trace_id, chat_id)
    # The successor stays inside the same trace; crossing traces is a takeover.
    _validate_session(user_id, trace_id, new_owner_chat_id)
    return release_repo.handoff(
        project_key=project_key, user_id=user_id, actor_user_id=actor_user_id(user_id, actor),
        request_id=_request_id(request_id), expected_generation=_generation(expected_generation),
        claim_id=_text(claim_id, "claim_id", MAX_ID_LENGTH),
        trace_id=trace_id, chat_id=chat_id, new_owner_chat_id=new_owner_chat_id,
    )


def set_publisher(user_id: int, *, project: str, trace_id: str, chat_id: str,
                  expected_generation: int, claim_id: str, request_id: str,
                  publisher_chat_id: Optional[str],
                  quiescence_evidence: Optional[str] = None,
                  dispatch_params: Optional[dict] = None,
                  actor: Optional[str] = None) -> Tuple[DevRelease, bool]:
    project_key = resolve_project_key(project)
    trace_id = _text(trace_id, "trace_id", MAX_ID_LENGTH)
    chat_id = _text(chat_id, "chat_id", MAX_ID_LENGTH)
    publisher_chat_id = _text(publisher_chat_id, "publisher_chat_id", MAX_ID_LENGTH, required=False)
    quiescence_evidence = _text(
        quiescence_evidence, "quiescence_evidence", MAX_EVIDENCE_LENGTH, required=False
    )
    _validate_session(user_id, trace_id, chat_id)
    if publisher_chat_id:
        _validate_chat(user_id, publisher_chat_id)
    return release_repo.set_publisher(
        project_key=project_key, user_id=user_id, actor_user_id=actor_user_id(user_id, actor),
        request_id=_request_id(request_id), expected_generation=_generation(expected_generation),
        claim_id=_text(claim_id, "claim_id", MAX_ID_LENGTH),
        trace_id=trace_id, chat_id=chat_id, publisher_chat_id=publisher_chat_id,
        quiescence_evidence=quiescence_evidence, dispatch_params=dispatch_params,
    )


def _dispatch_replay_chat_id(slot: DevRelease, actor: str, request_id: str,
                             trace_id: str, chat_id: str, generation: int,
                             claim_id: str, quiescence_evidence: Optional[str],
                             dispatch_params: dict) -> Optional[str]:
    """Publisher chat this exact dispatch request already bound, if any.

    Mirrors the repository's request-id replay rule: only the latest transition
    can be an accepted retry, and a changed operation, actor, parameters or
    preconditions is a conflict rather than a new dispatch. Runs before the
    current generation check because binding already advanced the generation.
    """
    for index, entry in enumerate(slot.history):
        if entry.request_id != request_id:
            continue
        if index != len(slot.history) - 1:
            raise DevReleaseConflict(
                "request_id replay was superseded by a later transition", slot)
        params = entry.params or {}
        same = (
            entry.operation == "publisher"
            and entry.actor_user_id == actor
            and (entry.preconditions or {}) == {
                "expected_generation": generation, "claim_id": claim_id,
            }
            and params.get("trace_id") == trace_id
            and params.get("chat_id") == chat_id
            and params.get("quiescence_evidence") == quiescence_evidence
            and params.get("dispatch") == dispatch_params
        )
        if not same:
            raise DevReleaseConflict(
                "request_id was already used for a different operation, actor or parameters",
                slot,
            )
        bound_chat_id = params.get("publisher_chat_id")
        if not bound_chat_id:
            raise DevReleaseConflict("dispatch replay has no bound publisher chat", slot)
        return bound_chat_id
    return None


def prepare_dispatch(user_id: int, *, project: str, trace_id: str, chat_id: str,
                     expected_generation: int, claim_id: str, request_id: str,
                     message: str, work_dir: Optional[str] = None,
                     skill: Optional[str] = None, bot_name: Optional[str] = None,
                     bot_tier: Optional[str] = None, from_role: Optional[str] = None,
                     quiescence_evidence: Optional[str] = None,
                     actor: Optional[str] = None) -> Tuple[dict, DevRelease, Optional[str]]:
    """Validate an atomic dispatch request against the current owner slot.

    Read-only preflight: the caller creates the empty chat only after this
    passes, then binds it through the normal publisher transition. Returns the
    normalized dispatch fields, the observed slot, and the already-bound chat id
    when this request id is an exact retry.
    """
    project_key = resolve_project_key(project)
    trace_id = _text(trace_id, "trace_id", MAX_ID_LENGTH)
    chat_id = _text(chat_id, "chat_id", MAX_ID_LENGTH)
    claim_id = _text(claim_id, "claim_id", MAX_ID_LENGTH)
    generation = _generation(expected_generation)
    request_id = _request_id(request_id)
    message = _text(message, "message", MAX_DISPATCH_PROMPT_LENGTH)
    work_dir = _text(work_dir, "work_dir", MAX_WORK_DIR_LENGTH, required=False)
    skill = _text(skill, "skill", MAX_ID_LENGTH, required=False) or "dev"
    bot_name = _text(bot_name, "bot_name", MAX_ID_LENGTH, required=False)
    bot_tier = _text(bot_tier, "bot_tier", MAX_ID_LENGTH, required=False)
    from_role = _text(from_role, "from_role", MAX_ID_LENGTH, required=False) or "leader"
    quiescence_evidence = _text(
        quiescence_evidence, "quiescence_evidence", MAX_EVIDENCE_LENGTH, required=False
    )
    actor_id = actor_user_id(user_id, actor)
    slot = release_repo.get_slot(project_key)
    dispatch_params = {
        "message_sha256": hashlib.sha256(message.encode("utf-8")).hexdigest(),
        "work_dir": work_dir, "skill": skill, "bot_name": bot_name,
        "bot_tier": bot_tier, "from_role": from_role,
    }
    replay_chat_id = _dispatch_replay_chat_id(
        slot, actor_id, request_id, trace_id, chat_id, generation, claim_id,
        quiescence_evidence, dispatch_params,
    )
    if replay_chat_id is None:
        if not slot.active:
            raise DevReleaseConflict("project has no active claim", slot)
        if slot.owner_user_id != actor_id:
            raise DevReleaseDenied("the active claim belongs to another account", slot)
        if slot.claim_id != claim_id:
            raise DevReleaseConflict("claim_id does not match the current claim", slot)
        if slot.generation != generation:
            raise DevReleaseConflict(
                f"expected generation {generation}, slot is at {slot.generation}", slot
            )
        if slot.owner_trace_id != trace_id or slot.owner_chat_id != chat_id:
            raise DevReleaseDenied("actor is not the current owner session", slot)
        _validate_session(user_id, trace_id, chat_id)
        if slot.publisher_chat_id is not None and not quiescence_evidence:
            raise DevReleaseInvalid(
                "quiescence_evidence is required to replace or clear the current publisher"
            )
    fields = {
        "project": project, "project_key": project_key, "trace_id": trace_id,
        "chat_id": chat_id, "claim_id": claim_id,
        "expected_generation": generation, "request_id": request_id,
        "message": message, "work_dir": work_dir, "skill": skill,
        "bot_name": bot_name, "bot_tier": bot_tier, "from_role": from_role,
        "quiescence_evidence": quiescence_evidence, "dispatch": dispatch_params,
    }
    return fields, slot, replay_chat_id


def takeover(user_id: int, *, project: str, new_owner_trace_id: str, new_owner_chat_id: str,
             expected_generation: int, claim_id: str, request_id: str,
             authorization_reference: str, quiescence_evidence: str,
             actor: Optional[str] = None) -> Tuple[DevRelease, bool]:
    project_key = resolve_project_key(project)
    new_owner_trace_id = _text(new_owner_trace_id, "new_owner_trace_id", MAX_ID_LENGTH)
    new_owner_chat_id = _text(new_owner_chat_id, "new_owner_chat_id", MAX_ID_LENGTH)
    _validate_session(user_id, new_owner_trace_id, new_owner_chat_id)
    return release_repo.takeover(
        project_key=project_key, user_id=user_id, actor_user_id=actor_user_id(user_id, actor),
        request_id=_request_id(request_id), expected_generation=_generation(expected_generation),
        claim_id=_text(claim_id, "claim_id", MAX_ID_LENGTH),
        new_owner_trace_id=new_owner_trace_id, new_owner_chat_id=new_owner_chat_id,
        # The server records these attestations; it cannot itself verify that a
        # previous publisher's external work has really stopped.
        authorization_reference=_text(
            authorization_reference, "authorization_reference", MAX_EVIDENCE_LENGTH
        ),
        quiescence_evidence=_text(quiescence_evidence, "quiescence_evidence", MAX_EVIDENCE_LENGTH),
    )


def check(user_id: int, *, project: str, trace_id: str, chat_id: str, claim_id: str,
          expected_generation: int, role: str, actor: Optional[str] = None) -> dict:
    """Point-in-time eligibility observation. Read-only: it takes no lock, makes
    no transition, and is not a permit for whatever runs next.

    `trace_id` is always the *owning* trace, including for `role=publisher`: the
    trace is a coordinate of the claim, not of the delegate, so a publisher chat
    outside that trace still passes the owner's trace here.
    """
    if role not in ROLES:
        raise DevReleaseInvalid(f"role must be one of {', '.join(ROLES)}")
    project_key = resolve_project_key(project)
    trace_id = _text(trace_id, "trace_id", MAX_ID_LENGTH)
    chat_id = _text(chat_id, "chat_id", MAX_ID_LENGTH)
    claim_id = _text(claim_id, "claim_id", MAX_ID_LENGTH)
    generation = _generation(expected_generation)
    slot = release_repo.get_slot(project_key)

    reason = None
    if not slot.active:
        reason = "project has no active claim"
    elif slot.owner_user_id != actor_user_id(user_id, actor):
        reason = "the active claim belongs to another account"
    elif slot.claim_id != claim_id:
        reason = "claim_id does not match the current claim"
    elif slot.generation != generation:
        reason = f"expected generation {generation}, slot is at {slot.generation}"
    elif trace_id != slot.owner_trace_id:
        reason = "trace_id is not the owning todo ID"
    elif role == "owner":
        if chat_id != slot.owner_chat_id:
            reason = "chat_id is not the owning session"
    elif slot.publisher_chat_id:
        # A delegate exists, so only the delegate may execute.
        if chat_id != slot.publisher_chat_id:
            reason = "chat_id is not the delegated publisher"
    elif chat_id != slot.owner_chat_id:
        reason = "no publisher is delegated, so only the owner session may execute"

    return {"eligible": reason is None, "reason": reason, "role": role, "slot": slot}


# ---------------------------------------------------------------------------
# Authorized waiters (todo 3493 revision)
#
# An already-authorized coordinator enqueues once, ends its turn, and is woken
# with ownership already granted when its predecessor releases. There is no
# session-side polling, no blocking CLI wait, no question to Roy for contention
# alone, and no automatic takeover: a grant only ever follows an explicit
# release by the previous owner.
# ---------------------------------------------------------------------------


def _sha(value: Optional[str], field: str) -> str:
    text = _text(value, field, MAX_ID_LENGTH)
    if not _SHA.match(text):
        raise DevReleaseInvalid(f"{field} must be a 7-64 character hex commit id")
    return text


def _todo_ids(values) -> List[str]:
    if not values:
        raise DevReleaseInvalid("todo_ids is required")
    if len(values) > MAX_TODO_IDS:
        raise DevReleaseInvalid(f"todo_ids must name at most {MAX_TODO_IDS} todos")
    return [_text(value, "todo_ids", MAX_ID_LENGTH) for value in values]


def enqueue(user_id: int, *, project: str, trace_id: str, chat_id: str, waiter_id: str,
            request_id: str, authorization_reference: str, baseline_sha: str,
            candidate_sha: str, todo_ids: List[str], target: Optional[str] = None,
            delegate_chat_id: Optional[str] = None,
            delegate_message: Optional[str] = None,
            actor: Optional[str] = None) -> Tuple[DevRelease, DevReleaseWaiter, str]:
    """Atomic acquire-or-enqueue for an already-authorized coordinator.

    The authorization reference and frozen candidate identity are recorded as
    the caller's attestation. The server stores and replays them; it never
    verifies that Roy authorized this delta, and a grant is not authorization
    renewal. An optional warm-up delegate names this account's pre-created deploy
    chat and the execution message delivered only if the grant binds it.
    """
    project_key = resolve_project_key(project)
    trace_id = _text(trace_id, "trace_id", MAX_ID_LENGTH)
    chat_id = _text(chat_id, "chat_id", MAX_ID_LENGTH)
    delegate_chat_id = _text(
        delegate_chat_id, "delegate_chat_id", MAX_ID_LENGTH, required=False
    )
    delegate_message = _text(
        delegate_message, "delegate_message", MAX_DISPATCH_PROMPT_LENGTH, required=False
    )
    if delegate_chat_id and not delegate_message:
        raise DevReleaseInvalid("delegate_message is required with delegate_chat_id")
    if delegate_message and not delegate_chat_id:
        raise DevReleaseInvalid("delegate_chat_id is required with delegate_message")
    slot, waiter, outcome = release_repo.enqueue(
        project_key=project_key, user_id=user_id, actor_user_id=actor_user_id(user_id, actor),
        waiter_id=_text(waiter_id, "waiter_id", MAX_ID_LENGTH),
        request_id=_request_id(request_id),
        trace_id=trace_id,
        chat_id=chat_id,
        target=_text(target, "target", MAX_TARGET_LENGTH, required=False),
        authorization_reference=_text(
            authorization_reference, "authorization_reference", MAX_EVIDENCE_LENGTH),
        baseline_sha=_sha(baseline_sha, "baseline_sha"),
        candidate_sha=_sha(candidate_sha, "candidate_sha"),
        todo_ids=_todo_ids(todo_ids),
        delegate_chat_id=delegate_chat_id,
        delegate_message=delegate_message,
    )
    return slot, waiter, outcome


def cancel_waiter(user_id: int, *, project: str, trace_id: str, chat_id: str, waiter_id: str,
                  request_id: str) -> Tuple[DevRelease, DevReleaseWaiter, str]:
    """Withdraw a pending registration. Never releases an already-granted claim."""
    slot, waiter, outcome = release_repo.cancel_waiter(
        project_key=resolve_project_key(project), user_id=user_id,
        waiter_id=_text(waiter_id, "waiter_id", MAX_ID_LENGTH),
        request_id=_request_id(request_id),
        trace_id=_text(trace_id, "trace_id", MAX_ID_LENGTH),
        chat_id=_text(chat_id, "chat_id", MAX_ID_LENGTH),
    )
    return slot, waiter, outcome


def list_waiters(user_id: int, *, project: Optional[str] = None,
                 limit: int = 50) -> List[DevReleaseWaiter]:
    project_key = resolve_project_key(project) if project else None
    limit = max(1, min(int(limit), MAX_LIST_LIMIT))
    return release_repo.list_waiters(user_id, project_key=project_key, limit=limit)


def grant_message(waiter: DevReleaseWaiter, slot: DevRelease) -> str:
    """One human notice: project, holder, read-only state and the next command.

    Claim, waiter, event and generation ids stay off this notice. The receipt
    still carries them for ``y dev release waiters --verbose``.
    """
    target = slot.target or waiter.target or "none"
    publisher = slot.publisher_chat_id or "none"
    return (
        f"Publication slot for {waiter.project_key} is yours "
        f"(todo {waiter.trace_id}).\n"
        f"State: holder=this chat; target={target}; "
        f"candidate={waiter.candidate_sha[:8]}; publisher={publisher}; status=held.\n"
        f"Next: y dev release status --next."
    )


def self_acquired_grant(slot: DevRelease, chat_id: str) -> bool:
    """True when the enqueueing owner chat already holds an undelegated grant."""
    return (
        bool(slot.active)
        and slot.owner_chat_id == chat_id
        and slot.publisher_chat_id is None
    )


def recent_duplicate_grant(waiter: DevReleaseWaiter,
                           previous: Optional[DevReleaseWaiter],
                           now_unix: int) -> bool:
    """True when ``previous`` is a sent grant for the same wakeup coordinates
    inside the dedupe window."""
    if previous is None or previous.delivery_state != "sent":
        return False
    same_coordinates = (
        previous.project_key == waiter.project_key
        and previous.user_id == waiter.user_id
        and previous.trace_id == waiter.trace_id
        and previous.chat_id == waiter.chat_id
        and previous.target == waiter.target
        and previous.candidate_sha == waiter.candidate_sha
        and previous.authorization_reference == waiter.authorization_reference
    )
    if not same_coordinates or previous.updated_at_unix is None:
        return False
    elapsed = now_unix - previous.updated_at_unix
    return 0 <= elapsed <= GRANT_DEDUPE_WINDOW_SECONDS


def mark_self_acquired(project_key: str, waiter_id: str) -> Optional[DevReleaseWaiter]:
    """Record that the owner chat already holds its grant; no wakeup is owed."""
    return release_repo.mark_delivery(project_key, waiter_id, state="self_acquired",
                                      enqueue_needed=False)


def _stale_grant(slot: DevRelease, waiter: DevReleaseWaiter) -> bool:
    """True when this event would report an obsolete claim as live."""
    return not (
        slot.active
        and slot.claim_id == waiter.granted_claim_id
        and slot.owner_chat_id == waiter.chat_id
        and slot.owner_trace_id == waiter.trace_id
    )


def _clear_failed_delegate(waiter: DevReleaseWaiter, user_id: int) -> bool:
    """Clear a bound delegate whose execution delivery cannot proceed.

    Returns True once the slot no longer points at the failed delegate; the
    ordinary owner wakeup can then act as publisher. A transition conflict is
    retried by the outbox instead of overriding newer ownership.
    """
    slot = release_repo.get_slot(waiter.project_key)
    if slot.publisher_chat_id != waiter.delegate_chat_id:
        return True
    if not slot.active or slot.owner_user_id != waiter.user_id:
        return False
    try:
        slot, _ = release_repo.set_publisher(
            project_key=waiter.project_key, user_id=user_id,
            actor_user_id=waiter.user_id,
            request_id=f"delegate-fallback-{waiter.event_id}",
            expected_generation=slot.generation, claim_id=slot.claim_id,
            trace_id=slot.owner_trace_id, chat_id=slot.owner_chat_id,
            publisher_chat_id=None,
            quiescence_evidence="delegate publisher unavailable before execution delivery",
        )
        logger.warning(
            "[dev-release] cleared failed delegate binding waiter={} chat={}",
            waiter.waiter_id, waiter.delegate_chat_id,
        )
    except DevReleaseError as exc:
        logger.warning(
            "[dev-release] could not clear failed delegate binding waiter={} error={}",
            waiter.waiter_id, exc,
        )
        slot = release_repo.get_slot(waiter.project_key)
    return slot.publisher_chat_id != waiter.delegate_chat_id


async def deliver_grant(waiter: DevReleaseWaiter, user_id: int) -> str:
    """Deliver one durable grant wakeup; return the resulting delivery state.

    Safe to call from the API right after the granting commit and from the
    worker recovery pass, and safe to call again after a crash at any point:
    the append is deduplicated by event id and the broker send is repeated only
    when this event is the one that owes it. A waiter whose warm-up delegate was
    bound in the grant transaction sends the execution message to that chat
    instead of waking the owner; an unbound or failed delegate falls back to the
    ordinary owner wakeup and never receives an unbound message. Never raises: a
    failed wakeup is recorded for retry and never expires or reassigns the claim.
    """
    from storage.service import chat as chat_service
    from storage.service import vm_config as vm_service

    if waiter.delivery_state not in ("pending", "accepted"):
        return waiter.delivery_state

    try:
        slot = release_repo.get_slot(waiter.project_key)
        if _stale_grant(slot, waiter):
            release_repo.mark_delivery(waiter.project_key, waiter.waiter_id, state="superseded")
            return "superseded"

        # A retry that already knows what it owes uses that; one that crashed
        # before recording it re-sends, because a duplicate invocation is
        # absorbed by the worker's single-chat exclusion but a lost one is not.
        if waiter.delivery_state == "accepted":
            force_send = bool(waiter.enqueue_needed)
        else:
            force_send = (waiter.delivery_attempts or 0) > 0

        release_repo.mark_delivery(waiter.project_key, waiter.waiter_id,
                                   state="pending", attempt=True)

        async def _accept_and_send(target_chat, content, *, from_chat_id=None,
                                   from_role=None) -> str:
            # A grant wakeup is a machine event, not a human reply: it never
            # auto-resumes an awaiting todo (only human-message provenance or an
            # explicit `y todo status <id> active` does).
            acceptance = await chat_service.accept_dispatch(
                user_id, target_chat, content, trace_id=waiter.trace_id,
                from_chat_id=from_chat_id, from_role=from_role,
                event_id=waiter.event_id,
            )
            needs_send = force_send or not acceptance.already_running
            release_repo.mark_delivery(waiter.project_key, waiter.waiter_id,
                                       state="accepted", enqueue_needed=needs_send)
            if needs_send:
                chat_service.enqueue_chat_run(acceptance.chat, user_id=user_id,
                                              trace_id=waiter.trace_id)
            release_repo.mark_delivery(waiter.project_key, waiter.waiter_id,
                                       state="sent", enqueue_needed=False)
            return "sent"

        if (waiter.delegate_chat_id and waiter.delegate_message
                and slot.publisher_chat_id == waiter.delegate_chat_id):
            delegate_chat = await chat_service.get_chat(user_id, waiter.delegate_chat_id)
            delegate_error = None
            if delegate_chat is None:
                delegate_error = "delegate chat missing"
            else:
                try:
                    return await _accept_and_send(
                        delegate_chat, waiter.delegate_message,
                        from_chat_id=waiter.chat_id, from_role="leader",
                    )
                except chat_service.resume_gate.ChatReadOnly as exc:
                    chat_service.resume_gate.append_refusal_notice(
                        user_id, waiter.delegate_chat_id, waiter.event_id, exc)
                    delegate_error = f"chat_read_only:{exc.reason}"
                except vm_service.ChatDispatchDisabled as exc:
                    delegate_error = f"chat_dispatch_disabled:{exc}"
                except ValueError as exc:
                    delegate_error = f"invalid_delegate_target:{exc}"
            if delegate_error is not None:
                logger.warning(
                    "[dev-release] delegate unavailable waiter={} chat={} error={}; "
                    "clearing binding and falling back to owner wakeup",
                    waiter.waiter_id, waiter.delegate_chat_id, delegate_error,
                )
                if not _clear_failed_delegate(waiter, user_id):
                    raise RuntimeError(
                        f"failed delegate {waiter.delegate_chat_id!r} is still the bound publisher"
                    )
                # The binding was cleared in its own transaction; refresh the
                # local slot so the owner wakeup reports the current publisher.
                slot = release_repo.get_slot(waiter.project_key)

        chat = await chat_service.get_chat(user_id, waiter.chat_id)
        if chat is None:
            raise ValueError(f"chat {waiter.chat_id!r} not found")
        now_unix = get_unix_timestamp()
        previous = release_repo.recent_delivered_grant(
            waiter.project_key, user_id, waiter.trace_id, waiter.chat_id,
            waiter.target, waiter.candidate_sha, waiter.authorization_reference,
            since_unix=now_unix - GRANT_DEDUPE_WINDOW_SECONDS,
        )
        if recent_duplicate_grant(waiter, previous, now_unix):
            release_repo.mark_delivery(waiter.project_key, waiter.waiter_id,
                                       state="deduped", enqueue_needed=False)
            return "deduped"
        return await _accept_and_send(chat, grant_message(waiter, slot))
    except chat_service.resume_gate.ChatReadOnly as exc:
        release_repo.mark_delivery(
            waiter.project_key, waiter.waiter_id, state="failed", enqueue_needed=False,
            error=f"chat_read_only:{exc.reason}",
        )
        chat_service.resume_gate.append_refusal_notice(user_id, waiter.chat_id, waiter.event_id, exc)
        return "failed"
    except vm_service.ChatDispatchDisabled as exc:
        logger.warning("[dev-release] grant wakeup failed waiter={} error={}",
                       waiter.waiter_id, exc)
        release_repo.mark_delivery(
            waiter.project_key, waiter.waiter_id, state="failed", enqueue_needed=False,
            error=f"chat_dispatch_disabled:{exc}"[:MAX_EVIDENCE_LENGTH],
        )
        return "failed"
    except Exception as exc:  # noqa: BLE001 - recorded, retried by the recovery pass
        logger.warning("[dev-release] grant wakeup deferred waiter={} error={}",
                       waiter.waiter_id, exc)
        current = release_repo.get_waiter(waiter.project_key, waiter.waiter_id)
        state = current.delivery_state if current else "pending"
        release_repo.mark_delivery(waiter.project_key, waiter.waiter_id,
                                   state=state if state in ("pending", "accepted") else "pending",
                                   error=str(exc)[:MAX_EVIDENCE_LENGTH])
        return "pending"


async def deliver_granted_waiter(slot: DevRelease) -> Optional[str]:
    """Deliver the wakeup for the waiter this transition just granted, if any."""
    entry = slot.history[-1] if slot.history else None
    if entry is None:
        return None
    grant = entry.grant
    if not grant:
        return None
    waiter = release_repo.get_waiter(slot.project_key, grant["waiter_id"])
    if waiter is None or waiter.delivery_state != "pending":
        return None
    user = user_repo.get_user_by_user_id(waiter.user_id)
    if user is None:
        return None
    return await deliver_grant(waiter, user.id)
