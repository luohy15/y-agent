"""Telegram routing service — resolve a Telegram DM target for a user."""

from typing import Optional, Tuple

from loguru import logger

from storage.repository.user import get_user_by_id, unbind_telegram_id
from storage.util import (
    TelegramSendResult,
    get_telegram_bot_token,
    send_telegram_message_detailed,
)


def channel_state(user_id):
    user = get_user_by_id(user_id)
    peer = user.telegram_id if user else None
    return {"peer": peer, "bound": bool(peer), "status": "active" if peer else "unbound",
            "token_configured": bool(get_telegram_bot_token())}


def unbind_owner(user_id):
    user = get_user_by_id(user_id)
    if user and user.telegram_id:
        unbind_telegram_id(user.telegram_id, owner_id=user_id)


def resolve_target(user_id: int, role: Optional[str] = None) -> Optional[Tuple[str, int]]:
    """Resolve a Telegram delivery target for a user.

    Only role in (None, '', 'manager') resolves, to the user's DM via
    user.telegram_id. Any other role name is rejected outright — the
    Telegram group is retired, so a non-manager role never falls through to
    DM; it simply has no Telegram delivery.

    Returns (bot_token, tg_chat_id) or None if no valid target.
    """
    bot_token = get_telegram_bot_token()
    if not bot_token:
        return None

    if role and role != 'manager':
        logger.debug("telegram: role '{}' is not eligible for Telegram delivery", role)
        return None

    user = get_user_by_id(user_id)
    if not user or not user.telegram_id:
        logger.debug("telegram: no telegram_id for user_id={}", user_id)
        return None
    return (bot_token, user.telegram_id)


def send_delivery(user_id: int, text: str, *, images=None) -> TelegramSendResult:
    """Deliver text or optional images to the user's Telegram DM.

    Media paths and provider details stay in this adapter; the gateway owns
    channel selection, entry recording and delivery write-back.
    """
    target = resolve_target(user_id)
    if not target:
        return TelegramSendResult(ok=False, failure_reason="telegram_unavailable")
    bot_token, tg_chat_id = target
    images = [str(image_path) for image_path in (images or []) if image_path]
    if not images:
        return send_telegram_message_detailed(bot_token, tg_chat_id, text)
    from agent.config import resolve_vm_config
    from agent.telegram_delivery import send_telegram_photo_reference

    vm_config = resolve_vm_config(user_id)
    delivered = 0
    for index, image_path in enumerate(images):
        caption = text if index == 0 and text else None
        try:
            sent = send_telegram_photo_reference(
                bot_token, tg_chat_id, image_path, caption=caption, vm_config=vm_config,
            )
        except Exception:
            logger.exception("telegram photo delivery failed user_id={} path={}", user_id, image_path)
            sent = False
        if not sent:
            return TelegramSendResult(
                ok=False,
                failure_reason="telegram_photo_failed",
                recipient=str(tg_chat_id),
                chunk_count=delivered,
            )
        delivered += 1
    return TelegramSendResult(
        ok=True,
        provider_code="200",
        recipient=str(tg_chat_id),
        chunk_count=delivered,
    )
