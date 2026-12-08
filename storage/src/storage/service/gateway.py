"""Host notification gateway. Preference picks WeChat or Telegram; the other is the fallback."""

from dataclasses import dataclass
from typing import Optional

from loguru import logger

from storage.repository.chat import chat_exists
from storage.service import user_preference as user_pref_service
from storage.service import wechat as wechat_service
from storage.service.reply_route import format_chat_route
from storage.service.telegram import resolve_target
from storage.util import send_telegram_message_checked

CHANNEL_KEY = "notify_channel"
CHANNELS = ("wechat", "telegram")


@dataclass
class GatewayResult:
    ok: bool
    channel: Optional[str] = None
    fallback_from: Optional[str] = None
    preference: Optional[str] = None
    error: Optional[str] = None
    # Set when WeChat's current token cannot deliver a proactive text
    # (quota | expired | none). No WeChat row is written; the gateway still tries
    # the other bound channel, and this reason is the failure when none delivers.
    deferred: Optional[str] = None

    def __bool__(self):
        return self.ok

    def to_dict(self):
        payload = {
            "ok": self.ok,
            "channel": self.channel,
            "fallback_from": self.fallback_from,
            "preference": self.preference,
        }
        if self.error:
            payload["error"] = self.error
        if self.deferred:
            payload["deferred"] = self.deferred
        return payload


def resolve_order(pref, availability):
    """Channels to try: preferred first, then the other, skipping unavailable ones.

    A missing availability flag is unavailable. An unknown preference means telegram.
    """
    preferred = pref if pref in CHANNELS else "telegram"
    other = "telegram" if preferred == "wechat" else "wechat"
    if isinstance(availability, dict):
        flags = {name: bool(availability.get(name)) for name in CHANNELS}
    else:
        present = set(availability or ())
        flags = {name: name in present for name in CHANNELS}
    return [name for name in (preferred, other) if flags[name]]


def _preference(user_id):
    row = user_pref_service.get_preference(user_id, CHANNEL_KEY)
    value = row.value if row else None
    return value if value in CHANNELS else "telegram"


def _stored_preference(user_id):
    row = user_pref_service.get_preference(user_id, CHANNEL_KEY)
    value = row.value if row else None
    return value if value in CHANNELS else None


def set_channel(user_id, channel):
    if channel == "default":
        user_pref_service.delete_preference(user_id, CHANNEL_KEY)
        return "telegram"
    if channel not in CHANNELS:
        raise ValueError("channel must be wechat, telegram, or default")
    user_pref_service.upsert_preference(user_id, CHANNEL_KEY, channel)
    return channel


def _wechat_available(user_id):
    return bool(wechat_service.notify_available(user_id))


def _telegram_available(user_id):
    return resolve_target(user_id) is not None


def _wechat_send(user_id, text):
    return wechat_service.notify_user(user_id, text)


def _telegram_send(user_id, text):
    target = resolve_target(user_id)
    if not target:
        return False
    return bool(send_telegram_message_checked(target[0], target[1], text))


def _flag(hook, user_id):
    try:
        return bool(hook(user_id) if callable(hook) else hook)
    except Exception:
        logger.exception("gateway probe failed user_id={}", user_id)
        return False


def _deliver(hook, user_id, text):
    """The hook's own outcome; a WeChat attempt returns a NotifyResult, not a bool."""
    return hook(user_id, text) if callable(hook) else hook


def status(user_id):
    pref = _preference(user_id)
    availability = {
        "wechat": _flag(_wechat_available, user_id),
        "telegram": _flag(_telegram_available, user_id),
    }
    return {
        "preference": pref,
        "stored": _stored_preference(user_id),
        "availability": availability,
        "order": resolve_order(pref, availability),
    }


def send(user_id, text, reply_chat=None) -> GatewayResult:
    if not isinstance(text, str) or not text.strip():
        return GatewayResult(False)
    if reply_chat is not None:
        try:
            prefixed = format_chat_route(reply_chat, text)
        except ValueError:
            return GatewayResult(False, error="chat_not_found")
        if not chat_exists(user_id, reply_chat):
            return GatewayResult(False, error="chat_not_found")
        text = prefixed
    try:
        pref = _preference(user_id)
    except Exception:
        logger.exception("gateway preference failed user_id={}", user_id)
        return GatewayResult(False)
    availability = {
        "wechat": _flag(_wechat_available, user_id),
        "telegram": _flag(_telegram_available, user_id),
    }
    order = resolve_order(pref, availability)
    deferred = None
    failure = None
    for index, channel in enumerate(order):
        hook = _wechat_send if channel == "wechat" else _telegram_send
        try:
            outcome = _deliver(hook, user_id, text)
        except Exception:
            logger.exception("gateway send failed user_id={} channel={}", user_id, channel)
            outcome = None
        if channel == "wechat" and getattr(outcome, "status", None) == "deferred":
            # No WeChat row was written: the provider window cannot deliver a
            # proactive text, so try the other bound channel immediately. The
            # reason is kept for the failure result when none delivers.
            logger.warning("gateway deferred user_id={} channel=wechat reason={}", user_id, outcome.reason)
            deferred = outcome
            continue
        if not outcome:
            failure = getattr(outcome, "reason", None) or failure
            continue
        fallback = pref if channel != pref else None
        if fallback:
            if deferred is not None and pref == "wechat":
                reason = "deferred"
            else:
                reason = "failed" if pref in order[:index] else "unavailable"
            logger.warning(
                "gateway fallback user_id={} from={} to={} reason={}",
                user_id, fallback, channel, reason,
            )
        logger.info("gateway sent user_id={} channel={} preference={}", user_id, channel, pref)
        return GatewayResult(True, channel=channel, fallback_from=fallback, preference=pref)
    if deferred is not None:
        return GatewayResult(False, channel="wechat", preference=pref,
                             error=deferred.reason, deferred=deferred.window)
    logger.warning("gateway undelivered user_id={} preference={} order={}",
                   user_id, pref, ",".join(order) or "none")
    return GatewayResult(False, preference=pref, error=failure or ("no_channel" if not order else None))
