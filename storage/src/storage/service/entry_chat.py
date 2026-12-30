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

# A single entry row is bounded like any long-lived chat row; once it reaches
# either bound, the next message starts a new historical row and the newest row
# remains the only externally visible entry chat.
ENTRY_MAX_MESSAGES = 1000
ENTRY_MAX_JSON_CHARS = 1_000_000


def default_reply_route() -> dict:
    """The default reply route: the general Manager.

    Reply-routing rules (explicit prefixes and reply-to mappings) are not
    implemented yet, so every message records this default.
    """
    return {"kind": "manager", "manager_identity": MANAGER_IDENTITY_GENERAL}


def resolve_reply_route(route=None) -> dict:
    """Resolve an inbound reply route; currently always the general Manager."""
    return default_reply_route()


def delivery_payload(
    status: str,
    *,
    delivery_id: Optional[str] = None,
    failure_reason: Optional[str] = None,
    delivered_at_unix: Optional[int] = None,
) -> dict:
    payload = {"status": status}
    if delivery_id:
        payload["delivery_id"] = delivery_id
    if failure_reason:
        payload["failure_reason"] = str(failure_reason)[:200]
    if delivered_at_unix is not None:
        payload["delivered_at_unix"] = int(delivered_at_unix)
    return payload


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
        reply_route=reply_route if reply_route is not None else resolve_reply_route(),
        delivery=delivery,
    )


def append_message_sync(user_id: int, message: Message) -> Optional[Message]:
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


def update_message_sync(
    user_id: int,
    message_id: str,
    *,
    delivery=None,
    external_id: Optional[str] = None,
) -> Optional[Message]:
    if not message_id:
        return None

    def mutate(current):
        target = next((msg for msg in current.messages if msg.id == message_id), None)
        if target is None:
            return None
        if delivery is not None:
            target.delivery = delivery
        if external_id is not None:
            target.external_id = str(external_id)
        return target

    for chat in chat_repo.find_chats_by_role(user_id, ENTRY_ROLE):
        if not any(msg.id == message_id for msg in chat.messages):
            continue
        _chat, result = chat_repo.mutate_chat_locked(
            chat.id, mutate, user_id=user_id,
        )
        return result
    return None


async def record_inbound(user_id: Optional[int], **kwargs) -> Optional[Message]:
    return await asyncio.to_thread(record_inbound_sync, user_id, **kwargs)


async def record_outbound(user_id: Optional[int], **kwargs) -> Optional[Message]:
    return await asyncio.to_thread(record_outbound_sync, user_id, **kwargs)


async def update_message(user_id: int, message_id: str, **kwargs) -> Optional[Message]:
    return await asyncio.to_thread(update_message_sync, user_id, message_id, **kwargs)
