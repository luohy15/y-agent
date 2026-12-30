"""Host notification gateway. WeChat-first by default; cross-channel fallback is opt-in."""

import hashlib
import re
import secrets
from dataclasses import dataclass
from typing import Optional

from loguru import logger

from storage.database.base import get_db
from storage.entity.gateway_delivery import GatewayDeliveryEntity
from storage.repository import todo as todo_repo
from storage.repository.chat import (
    chat_exists,
    effective_manager_identity,
    get_chat_sync,
)
from storage.role import ROOT_ROLE, effective_role
from storage.service import user_preference as user_pref_service
from storage.service import wechat as wechat_service
from storage.service import telegram as telegram_service
from storage.service.reply_route import (
    format_chat_route,
    format_outbound_route,
    format_todo_title,
)
from storage.service.telegram import resolve_target
from storage.util import (
    TelegramSendResult,
    get_unix_timestamp,
)

CHANNEL_KEY = "notify_channel"
FALLBACK_KEY = "notify_fallback"
CHANNELS = ("wechat", "telegram")
CONTENT_PREVIEW_MAX = 120
_TODO_ID_RE = re.compile(r"[0-9]+")
_CHAT_ID_RE = re.compile(r"[0-9a-f]{6}")


def _route_manager_identity(user_id, chat_id):
    """Root Manager identity of a source chat, or None for non-Manager chats."""
    try:
        chat = get_chat_sync(user_id, chat_id)
    except Exception:
        logger.exception("gateway route chat lookup failed user_id={} chat_id={}", user_id, chat_id)
        return None
    if chat is None or effective_role(chat.role, chat.topic) != ROOT_ROLE:
        return None
    identity = effective_manager_identity(chat.role, chat.topic, chat.manager_identity)
    return identity or None


def _source_todo_title(user_id, todo_id):
    """Normalized/truncated title of the source todo, or None when unavailable."""
    try:
        todo = todo_repo.get_todo(user_id, todo_id)
    except Exception:
        logger.exception("gateway todo title lookup failed user_id={} todo_id={}", user_id, todo_id)
        return None
    if todo is None:
        return None
    return format_todo_title(getattr(todo, "name", None)) or None


def _validate_source_ids(todo_id, chat_id) -> None:
    if todo_id is not None and not (
        isinstance(todo_id, str) and _TODO_ID_RE.fullmatch(todo_id)
    ):
        raise ValueError("todo_id must be all digits")
    if chat_id is not None and not (
        isinstance(chat_id, str) and _CHAT_ID_RE.fullmatch(chat_id)
    ):
        raise ValueError("chat_id must be 6 lowercase hex characters")


@dataclass
class GatewayResult:
    ok: bool
    channel: Optional[str] = None
    fallback_from: Optional[str] = None
    preference: Optional[str] = None
    error: Optional[str] = None
    # Set when WeChat's current token cannot deliver immediately
    # (quota | expired | none). When fallback is off, the row is queued as
    # `blocked_on_context` (`ok=True, status="deferred"`). When fallback is on,
    # no WeChat row is written and the other bound channel is tried instead.
    deferred: Optional[str] = None
    delivery_id: Optional[str] = None
    status: Optional[str] = None

    def __bool__(self):
        return self.ok

    def to_dict(self):
        payload = {
            "ok": self.ok,
            "channel": self.channel,
            "fallback_from": self.fallback_from,
            "preference": self.preference,
        }
        if self.delivery_id:
            payload["delivery_id"] = self.delivery_id
        if self.status:
            payload["status"] = self.status
        if self.error:
            payload["error"] = self.error
        if self.deferred:
            payload["deferred"] = self.deferred
        return payload


def _availability_flags(availability):
    if isinstance(availability, dict):
        return {name: bool(availability.get(name)) for name in CHANNELS}
    present = set(availability or ())
    return {name: name in present for name in CHANNELS}


def resolve_preferred(pref, availability=None):
    """Effective preferred channel: explicit pref, else bound/available (wechat over telegram)."""
    if pref in CHANNELS:
        return pref
    if availability is not None:
        flags = _availability_flags(availability)
        if flags["wechat"]:
            return "wechat"
        if flags["telegram"]:
            return "telegram"
    return "wechat"


def resolve_order(pref, availability, fallback=False):
    """Channels to try: preferred first, then the other only when fallback is enabled.

    When `pref` is unset/unknown, picks an available channel preferring WeChat
    over Telegram so existing single-channel users suffer no regression.
    """
    flags = _availability_flags(availability)
    preferred = resolve_preferred(pref, flags)
    other = "telegram" if preferred == "wechat" else "wechat"
    candidates = (preferred, other) if fallback else (preferred,)
    return [name for name in candidates if flags[name]]


def _stored_preference(user_id):
    row = user_pref_service.get_preference(user_id, CHANNEL_KEY)
    value = row.value if row else None
    return value if value in CHANNELS else None


def _preference(user_id, availability=None):
    return resolve_preferred(_stored_preference(user_id), availability)


def _fallback_enabled(user_id) -> bool:
    row = user_pref_service.get_preference(user_id, FALLBACK_KEY)
    value = (row.value or "").strip().lower() if row and isinstance(row.value, str) else ""
    return value == "on"


def set_channel(user_id, channel):
    if channel == "default":
        user_pref_service.delete_preference(user_id, CHANNEL_KEY)
        return "wechat"
    if channel not in CHANNELS:
        raise ValueError("channel must be wechat, telegram, or default")
    user_pref_service.upsert_preference(user_id, CHANNEL_KEY, channel)
    return channel


def set_fallback(user_id, value) -> bool:
    if value == "default":
        user_pref_service.delete_preference(user_id, FALLBACK_KEY)
        return False
    if value is True or (isinstance(value, str) and value.strip().lower() == "on"):
        user_pref_service.upsert_preference(user_id, FALLBACK_KEY, "on")
        return True
    if value is False or (isinstance(value, str) and value.strip().lower() == "off"):
        user_pref_service.upsert_preference(user_id, FALLBACK_KEY, "off")
        return False
    raise ValueError("fallback must be on, off, or default")


def _wechat_available(user_id, *, require_heartbeat=True):
    return bool(wechat_service.notify_available(user_id, require_heartbeat=require_heartbeat))


def _telegram_available(user_id):
    return resolve_target(user_id) is not None


def _wechat_send(
    user_id,
    text,
    *,
    delivery_id=None,
    delivery_record=None,
    queue_when_blocked=False,
    allow_stale_heartbeat=False,
):
    return wechat_service.notify_user(
        user_id,
        text,
        delivery_id=delivery_id,
        delivery_record=delivery_record,
        queue_when_blocked=queue_when_blocked,
        allow_stale_heartbeat=allow_stale_heartbeat,
    )


def _telegram_send(user_id, text, *, images=None):
    if resolve_target(user_id) is None:
        return TelegramSendResult(ok=False, failure_reason="telegram_unavailable")
    return telegram_service.send_delivery(user_id, text, images=images)


def _flag(hook, user_id, **kwargs):
    try:
        if not callable(hook):
            return bool(hook)
        return bool(hook(user_id, **kwargs) if kwargs else hook(user_id))
    except TypeError:
        if kwargs:
            return bool(hook(user_id))
        logger.exception("gateway probe failed user_id={}", user_id)
        return False
    except Exception:
        logger.exception("gateway probe failed user_id={}", user_id)
        return False


def _deliver(hook, user_id, text, **kwargs):
    """Invoke a channel delivery hook, tolerating simpler test stubs without kwargs."""
    if not callable(hook):
        return hook
    if not kwargs:
        return hook(user_id, text)
    try:
        return hook(user_id, text, **kwargs)
    except TypeError:
        return hook(user_id, text)


def build_delivery_record(
    *,
    delivery_id: str,
    user_id: int,
    text: str,
    message_type: str,
    channel: Optional[str],
    preferred_channel: Optional[str],
    recipient: Optional[str],
    chunk_count: int,
    status: str,
    provider_code: Optional[str] = None,
    failure_reason: Optional[str] = None,
    retry_count: int = 0,
    sent_at_unix: Optional[int] = None,
    delivered_at_unix: Optional[int] = None,
) -> dict:
    """Build a credential-free GatewayDeliveryEntity column dict."""
    msg_type = (message_type or "general").strip() or "general"
    return {
        "delivery_id": delivery_id,
        "user_id": user_id,
        "recipient": str(recipient) if recipient is not None and str(recipient) else None,
        "channel": channel,
        "preferred_channel": preferred_channel,
        "message_type": msg_type,
        "content_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "content_preview": text[:CONTENT_PREVIEW_MAX],
        "content_length": len(text),
        "chunk_count": int(chunk_count or 0),
        "status": status,
        "provider_code": str(provider_code) if provider_code is not None else None,
        "failure_reason": str(failure_reason)[:200] if failure_reason else None,
        "retry_count": int(retry_count or 0),
        "sent_at_unix": int(sent_at_unix if sent_at_unix is not None else get_unix_timestamp()),
        "delivered_at_unix": int(delivered_at_unix) if delivered_at_unix is not None else None,
    }


def _record_delivery(record: dict) -> None:
    """Fail-safe persistence of one gateway delivery row; never blocks sending."""
    try:
        with get_db() as db:
            db.add(GatewayDeliveryEntity(**record))
    except Exception:
        logger.exception(
            "gateway delivery record failed delivery_id={} user_id={}",
            record.get("delivery_id"),
            record.get("user_id"),
        )


def _record_notified(user_id, todo_id, chat_id, result, status) -> None:
    """Fail-safe todo history marker for a delivered or queued gateway notice."""
    try:
        from storage.service import todo as todo_service

        todo_service.append_history(
            user_id, todo_id, action="notified",
            note=(
                f"channel={result.channel} status={status} "
                f"delivery_id={result.delivery_id} chat_id={chat_id}"
            ),
        )
    except Exception:
        logger.exception(
            "gateway notified history failed user_id={} todo_id={}", user_id, todo_id,
        )


def status(user_id):
    stored = _stored_preference(user_id)
    fallback = _fallback_enabled(user_id)
    availability = {
        "wechat": _flag(_wechat_available, user_id),
        "telegram": _flag(_telegram_available, user_id),
    }
    pref = resolve_preferred(stored, availability)
    return {
        "preference": pref,
        "stored": stored,
        "fallback": fallback,
        "availability": availability,
        "order": resolve_order(stored, availability, fallback=fallback),
    }


def send(
    user_id,
    text,
    reply_chat=None,
    *,
    message_type="general",
    record_entry=True,
    images=None,
    channel=None,
    entry_message_id=None,
    todo_id=None,
    chat_id=None,
) -> GatewayResult:
    from storage.service import entry_chat

    _validate_source_ids(todo_id, chat_id)
    text_value = text if isinstance(text, str) else ""
    image_list = [str(image_path) for image_path in (images or []) if image_path]
    if channel is not None and channel not in CHANNELS:
        return GatewayResult(False, error="invalid_channel", status="failed")
    forced_channel = channel

    if not text_value.strip() and not image_list:
        return GatewayResult(False)
    if reply_chat is not None:
        if not (isinstance(reply_chat, str) and _CHAT_ID_RE.fullmatch(reply_chat)):
            return GatewayResult(False, error="chat_not_found")
        if not chat_exists(user_id, reply_chat):
            return GatewayResult(False, error="chat_not_found")
    route_chat_id = chat_id if chat_id is not None else reply_chat
    todo_title = _source_todo_title(user_id, todo_id) if todo_id is not None else None
    if route_chat_id is not None:
        try:
            text_value = format_chat_route(
                route_chat_id,
                text_value,
                todo_id=todo_id,
                manager_identity=_route_manager_identity(user_id, route_chat_id),
                todo_title=todo_title,
            )
        except ValueError:
            return GatewayResult(False, error="chat_not_found")
    elif todo_id is not None:
        text_value = format_outbound_route(
            text_value, todo_id=todo_id, todo_title=todo_title,
        )

    def finish(result, outcome=None):
        status = result.status or ("sent" if result.ok else "failed")
        failure_reason = result.error
        if not failure_reason and status == "failed":
            failure_reason = "send_failed"
        if not failure_reason and status == "deferred":
            failure_reason = "window_closed"
        delivery = entry_chat.delivery_payload(
            status,
            delivery_id=result.delivery_id,
            failure_reason=failure_reason,
            delivered_at_unix=get_unix_timestamp() if status == "sent" else None,
        )
        if record_entry:
            try:
                source = "session" if (message_type or "").startswith("manager_") else "system"
                external_id = None
                if result.channel == "telegram" and outcome is not None:
                    message_id = getattr(outcome, "message_id", None)
                    if message_id:
                        external_id = f"telegram:{message_id}"
                entry_chat.record_outbound_sync(
                    user_id,
                    content=text_value,
                    source=source,
                    external_id=external_id,
                    images=image_list or None,
                    delivery=delivery,
                )
            except Exception:
                logger.exception("entry chat gateway record failed user_id={}", user_id)
        elif entry_message_id:
            try:
                entry_chat.update_message_sync(
                    user_id, str(entry_message_id), delivery=delivery,
                )
            except Exception:
                logger.exception("entry chat gateway writeback failed user_id={}", user_id)
        if result.ok and status in {"sent", "queued", "deferred"} and todo_id and chat_id:
            _record_notified(user_id, todo_id, chat_id, result, status)
        return result

    delivery_id = secrets.token_hex(16)
    sent_at_unix = get_unix_timestamp()
    try:
        stored = None if forced_channel else _stored_preference(user_id)
        fallback = False if forced_channel else _fallback_enabled(user_id)
    except Exception:
        logger.exception("gateway preference failed user_id={}", user_id)
        _record_delivery(build_delivery_record(
            delivery_id=delivery_id,
            user_id=user_id,
            text=text_value,
            message_type=message_type,
            channel=None,
            preferred_channel=forced_channel,
            recipient=None,
            chunk_count=0,
            status="failed",
            failure_reason="preference_error",
            sent_at_unix=sent_at_unix,
        ))
        return finish(GatewayResult(False, error="preference_error", delivery_id=delivery_id, status="failed"))
    availability = {
        "wechat": _flag(_wechat_available, user_id, require_heartbeat=fallback),
        "telegram": _flag(_telegram_available, user_id),
    }
    if forced_channel:
        pref = forced_channel
        order = [forced_channel]
    else:
        pref = resolve_preferred(stored, availability)
        order = resolve_order(stored, availability, fallback=fallback)
    deferred = None
    last_outcome = None
    last_channel = None
    failure = None
    for index, channel_name in enumerate(order):
        try:
            if channel_name == "wechat":
                if image_list:
                    outcome = TelegramSendResult(ok=False, failure_reason="media_failed")
                else:
                    wechat_base_record = build_delivery_record(
                        delivery_id=delivery_id,
                        user_id=user_id,
                        text=text_value,
                        message_type=message_type,
                        channel="wechat",
                        preferred_channel=pref,
                        recipient=None,
                        chunk_count=0,
                        status="queued",
                        sent_at_unix=sent_at_unix,
                    )
                    outcome = _deliver(
                        _wechat_send,
                        user_id,
                        text_value,
                        delivery_id=delivery_id,
                        delivery_record=wechat_base_record,
                        queue_when_blocked=not fallback,
                        allow_stale_heartbeat=not fallback,
                    )
            else:
                outcome = _deliver(
                    _telegram_send, user_id, text_value, images=image_list or None,
                )
        except Exception as exc:
            logger.exception("gateway send failed user_id={} channel={}", user_id, channel_name)
            outcome = None
            last_outcome = None
            last_channel = channel_name
            failure = f"{channel_name}_exception:{type(exc).__name__}"
            continue
        if channel_name == "wechat" and getattr(outcome, "status", None) == "deferred":
            if getattr(outcome, "queued", False):
                logger.warning(
                    "gateway deferred_queued user_id={} channel=wechat reason={} delivery_id={}",
                    user_id, outcome.reason, delivery_id,
                )
                if not getattr(outcome, "delivery_recorded", False):
                    _record_delivery(build_delivery_record(
                        delivery_id=delivery_id,
                        user_id=user_id,
                        text=text_value,
                        message_type=message_type,
                        channel="wechat",
                        preferred_channel=pref,
                        recipient=getattr(outcome, "recipient", None),
                        chunk_count=getattr(outcome, "chunk_count", 0) or 0,
                        status="deferred",
                        failure_reason=outcome.reason,
                        sent_at_unix=sent_at_unix,
                    ))
                return finish(GatewayResult(
                    True,
                    channel="wechat",
                    preference=pref,
                    deferred=outcome.window,
                    delivery_id=delivery_id,
                    status="deferred",
                ), outcome)
            # Explicit fallback mode: no WeChat row was written, so try the other
            # bound channel immediately without duplicate fan-out.
            logger.warning("gateway deferred user_id={} channel=wechat reason={}", user_id, outcome.reason)
            deferred = outcome
            last_outcome = outcome
            last_channel = "wechat"
            continue
        if not outcome:
            last_outcome = outcome
            last_channel = channel_name
            failure = (
                getattr(outcome, "failure_reason", None)
                or getattr(outcome, "reason", None)
                or failure
            )
            continue
        fallback_from = pref if channel_name != pref else None
        if fallback_from:
            if deferred is not None and pref == "wechat":
                reason = "deferred"
            else:
                reason = "failed" if pref in order[:index] else "unavailable"
            logger.warning(
                "gateway fallback user_id={} from={} to={} reason={}",
                user_id, fallback_from, channel_name, reason,
            )
        logger.info(
            "gateway sent user_id={} channel={} preference={} delivery_id={}",
            user_id, channel_name, pref, delivery_id,
        )
        if channel_name == "wechat":
            rec_status = "queued"
            delivered_at = None
            provider_code = None
            retry_count = 0
            chunk_count = getattr(outcome, "chunk_count", 1) or 1
        else:
            rec_status = "sent"
            delivered_at = get_unix_timestamp()
            provider_code = getattr(outcome, "provider_code", None) or "200"
            retry_count = getattr(outcome, "retry_count", 0) or 0
            chunk_count = getattr(outcome, "chunk_count", 1) or 1
        if not (channel_name == "wechat" and getattr(outcome, "delivery_recorded", False)):
            _record_delivery(build_delivery_record(
                delivery_id=delivery_id,
                user_id=user_id,
                text=text_value,
                message_type=message_type,
                channel=channel_name,
                preferred_channel=pref,
                recipient=getattr(outcome, "recipient", None),
                chunk_count=chunk_count,
                status=rec_status,
                provider_code=provider_code,
                retry_count=retry_count,
                sent_at_unix=sent_at_unix,
                delivered_at_unix=delivered_at,
            ))
        return finish(GatewayResult(
            True,
            channel=channel_name,
            fallback_from=fallback_from,
            preference=pref,
            delivery_id=delivery_id,
            status=rec_status,
        ), outcome)
    if deferred is not None:
        if last_channel == "telegram":
            rec_channel = "telegram"
            rec_code = getattr(last_outcome, "provider_code", None)
            rec_reason = getattr(last_outcome, "failure_reason", None) or deferred.reason
            rec_retry = getattr(last_outcome, "retry_count", 0) or 0
            rec_recipient = getattr(last_outcome, "recipient", None)
            rec_chunks = getattr(last_outcome, "chunk_count", 0) or 0
        else:
            # Unqueued deferred window with no other bound channel: terminal
            # non-delivery (HTTP 503), recorded as failed rather than deferred
            # so `deferred` exclusively represents queued redelivery rows.
            rec_channel = "wechat"
            rec_code = None
            rec_reason = deferred.reason
            rec_retry = 0
            rec_recipient = getattr(deferred, "recipient", None)
            rec_chunks = 0
        _record_delivery(build_delivery_record(
            delivery_id=delivery_id,
            user_id=user_id,
            text=text_value,
            message_type=message_type,
            channel=rec_channel,
            preferred_channel=pref,
            recipient=rec_recipient,
            chunk_count=rec_chunks,
            status="failed",
            provider_code=rec_code,
            failure_reason=rec_reason,
            retry_count=rec_retry,
            sent_at_unix=sent_at_unix,
        ))
        return finish(GatewayResult(
            False,
            channel="wechat",
            preference=pref,
            error=deferred.reason,
            deferred=deferred.window,
            delivery_id=delivery_id,
            status="failed",
        ), last_outcome)
    err = failure or ("no_channel" if not order else "send_failed")
    _record_delivery(build_delivery_record(
        delivery_id=delivery_id,
        user_id=user_id,
        text=text_value,
        message_type=message_type,
        channel=last_channel,
        preferred_channel=pref,
        recipient=getattr(last_outcome, "recipient", None),
        chunk_count=getattr(last_outcome, "chunk_count", 0) or 0,
        status="failed",
        provider_code=getattr(last_outcome, "provider_code", None),
        failure_reason=err,
        retry_count=getattr(last_outcome, "retry_count", 0) or 0,
        sent_at_unix=sent_at_unix,
    ))
    logger.warning(
        "gateway undelivered user_id={} preference={} order={} error={}",
        user_id, pref, ",".join(order) or "none", err,
    )
    return finish(GatewayResult(
        False,
        channel=last_channel,
        preference=pref,
        error=err,
        delivery_id=delivery_id,
        status="failed",
    ), last_outcome)
