"""Singleton per-user entry chat: the gateway layer's input/output record.

A user's latest ``chat.role='entry'`` row stores gateway inbound and outbound
messages (source, reply route, delivery status) in the existing
``chat.json_content`` message list; full rows split into historical entry rows
and only the newest row is exposed. Entry chats are never enqueued to the
worker and never appear in the default chat list. Channel-specific callers
only call the generic recorder functions here.
"""

import asyncio
import json
from typing import Optional

from loguru import logger

from storage.dto.chat import Chat, Message
from storage.repository import chat as chat_repo
from storage.role import ENTRY_ROLE
from storage.util import (
    generate_message_id,
    generate_unique_id,
    get_unix_timestamp,
    get_utc_iso8601_timestamp,
)

MANAGER_IDENTITY_GENERAL = "general"

# Gateway-level delivery vocabulary exposed by the entry chat. Channel adapter
# statuses, provider codes and outbox internals are normalized to this set.
DELIVERY_STATUSES = (
    "received",
    "pending",
    "queued",
    "deferred",
    "sent",
    "failed",
    "expired",
)
FAILURE_REASONS = (
    "unavailable",
    "window_closed",
    "send_failed",
    "media_failed",
    "read_only",
    "route_not_found",
    "route_failed",
    "expired",
)

# A single entry row is bounded like any long-lived chat row; once it reaches
# either bound, the next message starts a new historical row and the newest row
# remains the only externally visible entry chat.
ENTRY_MAX_MESSAGES = 1000
ENTRY_MAX_JSON_CHARS = 1_000_000


def default_reply_route() -> dict:
    """The default reply route: the general Manager."""
    return {"kind": "manager", "manager_identity": MANAGER_IDENTITY_GENERAL}


def resolve_reply_route(route=None) -> dict:
    """Normalize one recorded reply route to its gateway-level shape.

    Keeps `manager` (including a tag Manager identity), `chat`, and `todo`;
    missing or unknown values normalize to the general Manager default.
    """
    if not isinstance(route, dict):
        return default_reply_route()
    kind = route.get("kind")
    if kind == "manager":
        identity = route.get("manager_identity")
        normalized = (
            identity.strip().lower().replace("_", "-")
            if isinstance(identity, str) else ""
        )
        if not normalized or normalized == MANAGER_IDENTITY_GENERAL:
            normalized = MANAGER_IDENTITY_GENERAL
        return {"kind": "manager", "manager_identity": normalized}
    if kind in ("chat", "todo"):
        key = "chat_id" if kind == "chat" else "todo_id"
        ref = route.get(key)
        if ref is None:
            ref = route.get("ref")
        if isinstance(ref, (str, int)) and str(ref).strip():
            return {"kind": kind, key: str(ref).strip()}
        return default_reply_route()
    if kind == "tag":
        tag = route.get("tag")
        if tag is None:
            tag = route.get("manager_identity")
        if tag is None:
            tag = route.get("ref")
        if isinstance(tag, str) and tag.strip():
            normalized = tag.strip().lower().replace("_", "-")
            if normalized and normalized != MANAGER_IDENTITY_GENERAL:
                return {"kind": "manager", "manager_identity": normalized}
        return default_reply_route()
    return default_reply_route()


def normalize_delivery_status(status, failure_reason=None) -> str:
    """Map an adapter status onto the gateway-level delivery status set."""
    if status in DELIVERY_STATUSES:
        return status
    value = str(status or "").strip().lower()
    if value in ("blocked", "blocked_on_context"):
        return "deferred"
    if value in DELIVERY_STATUSES:
        return value
    if failure_reason:
        return "failed"
    return "received" if not value else "failed"


def normalize_failure_reason(reason, status=None) -> Optional[str]:
    """Map an adapter/provider failure reason onto the gateway-level whitelist."""
    if status == "sent" or not reason:
        return None
    value = str(reason).strip()
    if value in FAILURE_REASONS:
        return value
    low = value.lower()
    if "read_only" in low or "readonly" in low:
        return "read_only"
    if "window" in low or "blocked" in low or "quota" in low or "deferred" in low:
        return "window_closed"
    if "expired" in low or "stale" in low or "evict" in low:
        return "expired"
    if "not_found" in low or "not found" in low:
        return "route_not_found"
    if "photo" in low or "image" in low or "media" in low:
        return "media_failed"
    if "unavailable" in low or "no_channel" in low or "missing_target" in low:
        return "unavailable"
    if "route" in low or "dispatch" in low or "forward" in low:
        return "route_failed"
    return "send_failed"


def normalize_delivery(status=None, failure_reason=None):
    """Return `(status, failure_reason)` from the gateway-level whitelist."""
    normalized_status = normalize_delivery_status(status, failure_reason)
    normalized_reason = normalize_failure_reason(failure_reason, normalized_status)
    if normalized_status == "failed" and not normalized_reason:
        normalized_reason = "send_failed"
    elif normalized_status == "expired" and not normalized_reason:
        normalized_reason = "expired"
    return normalized_status, normalized_reason


def delivery_payload(
    status: str,
    *,
    delivery_id: Optional[str] = None,
    failure_reason: Optional[str] = None,
    delivered_at_unix: Optional[int] = None,
) -> dict:
    normalized_status, normalized_reason = normalize_delivery(status, failure_reason)
    payload = {"status": normalized_status}
    if delivery_id:
        payload["delivery_id"] = str(delivery_id)
    if normalized_reason:
        payload["failure_reason"] = normalized_reason
    if delivered_at_unix is not None:
        payload["delivered_at_unix"] = int(delivered_at_unix)
    return payload


def normalize_delivery_dict(delivery) -> dict:
    if not isinstance(delivery, dict):
        return delivery_payload("received")
    return delivery_payload(
        delivery.get("status") or "received",
        delivery_id=delivery.get("delivery_id"),
        failure_reason=delivery.get("failure_reason"),
        delivered_at_unix=delivery.get("delivered_at_unix"),
    )


def select_latest_entry_chat(chats) -> Optional[Chat]:
    """Pick the newest entry chat deterministically (updated_at desc, id desc)."""
    rows = [chat for chat in (chats or []) if chat is not None]
    if not rows:
        return None
    return max(rows, key=lambda chat: (chat.update_time or "", chat.id or ""))


def should_split_entry_chat(chat: Chat) -> bool:
    """Whether the latest entry row is full and the next message needs a new row."""
    if chat is None:
        return True
    if len(chat.messages) >= ENTRY_MAX_MESSAGES:
        return True
    return len(json.dumps(chat.to_dict(), ensure_ascii=False)) >= ENTRY_MAX_JSON_CHARS


def _create_entry_chat_sync(user_id: int) -> Chat:
    for _ in range(5):
        timestamp = get_utc_iso8601_timestamp()
        chat_id = generate_unique_id(
            lambda candidate: chat_repo.chat_id_exists(user_id, candidate),
            attempts=5,
        )
        chat = Chat(
            id=chat_id,
            create_time=timestamp,
            update_time=timestamp,
            messages=[],
            role=ENTRY_ROLE,
            running=False,
        )
        try:
            return chat_repo._insert_chat_sync(user_id, chat)
        except chat_repo.ChatIdCollision:
            continue
    raise RuntimeError("Failed to create a unique entry chat")


def find_entry_chat_sync(user_id: int) -> Optional[Chat]:
    return chat_repo.find_chat_by_role(user_id, ENTRY_ROLE)


def ensure_entry_chat_sync(user_id: int) -> Chat:
    """Return the user's latest entry chat, creating an empty idle row when absent."""
    chat = find_entry_chat_sync(user_id)
    if chat is not None:
        return chat
    return _create_entry_chat_sync(user_id)


async def ensure_entry_chat(user_id: int) -> Chat:
    return await asyncio.to_thread(ensure_entry_chat_sync, user_id)


def _build_message(
    *,
    role: str,
    content: str,
    source: Optional[str],
    external_id: Optional[str] = None,
    images=None,
    files=None,
    voice=None,
    reply_route=None,
    delivery=None,
    timestamp_ms: Optional[int] = None,
) -> Message:
    unix_timestamp = int(timestamp_ms) if timestamp_ms is not None else get_unix_timestamp()
    timestamp = get_utc_iso8601_timestamp()
    return Message(
        role=role,
        content=content if isinstance(content, str) else "",
        timestamp=timestamp,
        unix_timestamp=unix_timestamp,
        id=generate_message_id(),
        source=source,
        external_id=str(external_id) if external_id is not None else None,
        images=list(images) if images else None,
        files=list(files) if files else None,
        voice=voice,
        reply_route=resolve_reply_route(reply_route),
        delivery=(
            normalize_delivery_dict(delivery)
            if delivery is not None else None
        ),
    )


def append_message_sync(user_id: int, message: Message) -> Optional[Message]:
    if message.external_id:
        existing = find_by_external_id_sync(user_id, message.external_id)
        if existing is not None:
            return existing
    chat = find_entry_chat_sync(user_id)
    if chat is None or should_split_entry_chat(chat):
        chat = _create_entry_chat_sync(user_id)

    def mutate(current):
        if message.external_id:
            existing = next(
                (msg for msg in current.messages if msg.external_id == message.external_id),
                None,
            )
            if existing is not None:
                return existing
        current.messages.append(message)
        return message

    for _ in range(2):
        current_chat, result = chat_repo.mutate_chat_locked(
            chat.id, mutate, user_id=user_id,
        )
        if current_chat is not None:
            return result
        chat = _create_entry_chat_sync(user_id)
    return None


def record_inbound_sync(
    user_id: Optional[int],
    *,
    content: str,
    source: str = "gateway",
    external_id: Optional[str] = None,
    images=None,
    files=None,
    voice=None,
    reply_route=None,
    delivery=None,
    timestamp_ms: Optional[int] = None,
) -> Optional[Message]:
    if not user_id:
        return None
    try:
        message = _build_message(
            role="user",
            content=content or "",
            source=source,
            external_id=external_id,
            images=images,
            files=files,
            voice=voice,
            reply_route=reply_route,
            delivery=delivery if delivery is not None else delivery_payload("received"),
            timestamp_ms=timestamp_ms,
        )
        return append_message_sync(user_id, message)
    except Exception:
        logger.exception("entry chat inbound record failed user_id={}", user_id)
        return None


def record_outbound_sync(
    user_id: Optional[int],
    *,
    content: str,
    source: str = "session",
    external_id: Optional[str] = None,
    images=None,
    files=None,
    voice=None,
    reply_route=None,
    delivery=None,
    timestamp_ms: Optional[int] = None,
) -> Optional[Message]:
    if not user_id:
        return None
    try:
        message = _build_message(
            role="assistant",
            content=content or "",
            source=source,
            external_id=external_id,
            images=images,
            files=files,
            voice=voice,
            reply_route=reply_route,
            delivery=delivery if delivery is not None else delivery_payload(
                "sent", delivered_at_unix=get_unix_timestamp(),
            ),
            timestamp_ms=timestamp_ms,
        )
        return append_message_sync(user_id, message)
    except Exception:
        logger.exception("entry chat outbound record failed user_id={}", user_id)
        return None


def find_by_delivery_id_sync(user_id: int, delivery_id: str) -> Optional[Message]:
    if not delivery_id:
        return None
    for chat in chat_repo.find_chats_by_role(user_id, ENTRY_ROLE):
        for msg in chat.messages:
            if (msg.delivery or {}).get("delivery_id") == str(delivery_id):
                return msg
    return None


def find_by_external_id_sync(user_id: int, external_id: str) -> Optional[Message]:
    if not external_id:
        return None
    target_external = str(external_id)
    for chat in chat_repo.find_chats_by_role(user_id, ENTRY_ROLE):
        for msg in chat.messages:
            if msg.external_id == target_external:
                return msg
    return None


def _update_entry_message(user_id: int, match, mutate) -> Optional[Message]:
    for chat in chat_repo.find_chats_by_role(user_id, ENTRY_ROLE):
        if not any(match(msg) for msg in chat.messages):
            continue

        def locked_mutate(current):
            target = next((msg for msg in current.messages if match(msg)), None)
            if target is None:
                return None
            return mutate(target)

        _chat, result = chat_repo.mutate_chat_locked(
            chat.id, locked_mutate, user_id=user_id, touch=False,
        )
        return result
    return None


def update_message_sync(
    user_id: int,
    message_id: str,
    *,
    delivery=None,
    external_id: Optional[str] = None,
) -> Optional[Message]:
    if not message_id:
        return None

    def mutate(target):
        if delivery is not None:
            target.delivery = normalize_delivery_dict(delivery)
        if external_id is not None:
            target.external_id = str(external_id)
        return target

    return _update_entry_message(
        user_id, lambda msg: msg.id == message_id, mutate,
    )


def update_by_delivery_id_sync(
    user_id: int,
    delivery_id: str,
    *,
    status: Optional[str] = None,
    failure_reason: Optional[str] = None,
    delivered_at_unix: Optional[int] = None,
    delivery=None,
    external_id: Optional[str] = None,
) -> Optional[Message]:
    """Write delivery state back onto the entry outbound carrying `delivery_id`.

    Never creates a message and never refreshes the target row timestamp.
    """
    if not delivery_id:
        return None
    target_delivery_id = str(delivery_id)

    def match(msg):
        return (msg.delivery or {}).get("delivery_id") == target_delivery_id

    def mutate(target):
        if delivery is not None:
            target.delivery = normalize_delivery_dict(delivery)
        else:
            previous = target.delivery or {}
            next_status = status or previous.get("status") or "queued"
            next_delivered = (
                delivered_at_unix if delivered_at_unix is not None
                else previous.get("delivered_at_unix")
            )
            target.delivery = delivery_payload(
                next_status,
                delivery_id=target_delivery_id,
                failure_reason=failure_reason,
                delivered_at_unix=next_delivered,
            )
        if external_id is not None:
            target.external_id = str(external_id)
        return target

    return _update_entry_message(user_id, match, mutate)


def update_by_external_id_sync(
    user_id: int,
    external_id: str,
    *,
    delivery=None,
    reply_route=None,
) -> Optional[Message]:
    """Write back an entry message found by its opaque external id.

    Never creates a message and never refreshes the target row timestamp.
    """
    if not external_id:
        return None
    target_external = str(external_id)

    def match(msg):
        return msg.external_id == target_external

    def mutate(target):
        if delivery is not None:
            target.delivery = normalize_delivery_dict(delivery)
        if reply_route is not None:
            target.reply_route = resolve_reply_route(reply_route)
        return target

    return _update_entry_message(user_id, match, mutate)


async def record_inbound(user_id: Optional[int], **kwargs) -> Optional[Message]:
    return await asyncio.to_thread(record_inbound_sync, user_id, **kwargs)


async def record_outbound(user_id: Optional[int], **kwargs) -> Optional[Message]:
    return await asyncio.to_thread(record_outbound_sync, user_id, **kwargs)


async def update_message(user_id: int, message_id: str, **kwargs) -> Optional[Message]:
    return await asyncio.to_thread(update_message_sync, user_id, message_id, **kwargs)


async def update_by_delivery_id(user_id: int, delivery_id: str, **kwargs) -> Optional[Message]:
    return await asyncio.to_thread(
        update_by_delivery_id_sync, user_id, delivery_id, **kwargs,
    )


async def update_by_external_id(user_id: int, external_id: str, **kwargs) -> Optional[Message]:
    return await asyncio.to_thread(
        update_by_external_id_sync, user_id, external_id, **kwargs,
    )
