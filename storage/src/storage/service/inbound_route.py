"""Shared `/<todo_id>` and `/<tag>` inbound route resolution for every gateway channel."""

from typing import Optional, Tuple

from storage.dto.chat import Chat
from storage.repository import chat as chat_repo
from storage.repository import todo as todo_repo
from storage.repository import todo_share as todo_share_repo
from storage.repository.entity_tag import normalize_tag
from storage.role import COORDINATOR_ROLE, effective_role
from storage.service import leader_claim, notice_text
from storage.service import user_preference as user_pref_service
from storage.todo_sla import OPEN_STATUSES


def usage_notice(todo_id: str) -> str:
    return f"Usage: /{todo_id} <message>"


def validate_tag_route(user_id: int, tag) -> Tuple[Optional[str], Optional[str]]:
    """Validate one tag token against the owner's vocabulary.

    Returns `(normalized_tag, notice)`; `general` is the built-in general
    Manager identity and resolves without a vocabulary lookup, while an
    unregistered tag sets `notice`. Never creates vocabulary or a Manager
    session.
    """
    normalized = normalize_tag(tag)
    if normalized == "general":
        return "general", None
    language = user_pref_service.get_language(user_id)
    from storage.service import tag as tag_service

    if not normalized or not tag_service.vocabulary_has_tag(user_id, normalized):
        return None, notice_text.notice("tag_unknown", language, tag=normalized)
    return normalized, None


async def resolve_tag_route(
    user_id: int, tag, *, has_body: bool = True,
) -> Tuple[Optional[Chat], Optional[str], Optional[dict]]:
    """Resolve an inbound `/<tag>` prefix to the tag's active root Manager.

    Returns `(chat, notice, reply_route)`. The tag token is normalized and
    looked up exactly in the owner's tag vocabulary; `general` resolves to the
    built-in general Manager, unknown tags never fall back to the default
    Manager, and an empty message returns the localized usage notice. A valid
    identity ensures the empty idle Manager session the same way as the
    Manager-ensure path.
    """
    normalized, notice = validate_tag_route(user_id, tag)
    if notice:
        return None, notice, None
    language = user_pref_service.get_language(user_id)
    if not has_body:
        return None, notice_text.notice("tag_usage", language, tag=normalized), None
    from storage.service import chat as chat_service

    chat = await chat_service.ensure_manager_session(user_id, normalized)
    return chat, None, {"kind": "manager", "manager_identity": normalized}


async def resolve_todo_route(user_id: int, todo_id: str) -> Tuple[Optional[Chat], Optional[str]]:
    """Resolve an inbound `/<todo_id>` prefix to the todo's trace leader chat.

    Returns `(chat, None)` for an open todo that has a leader chat, else
    `(None, notice)`. Prefers the claimed leader chat when it still belongs to
    the todo's trace, then the latest leader-role chat of that trace. Never
    routes to a worker or handle chat and never creates a chat. A todo the
    caller does not own gets a read-only share notice when a live grant exists,
    otherwise not-found.
    """
    todo = todo_repo.get_todo(user_id, todo_id)
    if todo is None:
        if todo_share_repo.find_live_incoming(user_id, todo_id):
            return None, f"todo /{todo_id} is shared read-only"
        return None, f"todo /{todo_id} not found"
    if todo.status not in OPEN_STATUSES:
        return None, f"todo /{todo_id} is closed"
    target = None
    claim = leader_claim.get_view(todo)
    if claim.get("state") == "claimed" and claim.get("chat_id"):
        candidate = await chat_repo.get_chat(user_id, claim["chat_id"])
        if (
            candidate is not None
            and candidate.trace_id == todo.todo_id
            and effective_role(candidate.role, candidate.topic) == COORDINATOR_ROLE
        ):
            target = candidate
    if target is None:
        target = chat_repo.find_chat_by_role_and_trace(user_id, COORDINATOR_ROLE, todo.todo_id)
    if target is None:
        return None, f"no chat for todo /{todo_id}"
    return target, None
