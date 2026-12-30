import asyncio
import hmac
import os
import secrets
import time
from dataclasses import dataclass

from loguru import logger
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError

from storage.database.base import get_db
from storage.entity.bot_config import BotConfigEntity as Bot
from storage.entity.vm_config import VmConfigEntity as Node
from storage.entity.wechat import (
    WechatAccountEntity as Account, WechatBindingEntity as Binding, WechatContextEntity as Context,
    WechatInboundEntity as Inbound, WechatOutboxEntity as Outbox, WechatPeerEntity as Peer,
)
from storage.repository.wechat import digest
from storage.service import notice_text
from storage.service import user_preference as user_pref_service
from storage.service import vm_config as vm_service
from storage.service import wechat_provider as provider
from storage.service.user_access import request_admitted
from storage.util import get_unix_timestamp

QR_TTL = 480
CODE_TTL = 600
CODE_ATTEMPTS = 5
REFUSAL = "This WeChat account is not bound."
NOT_APPROVED = "This account is not approved."
WECHAT_BRIDGE_KEY = "Y_AGENT_WECHAT_BRIDGE_KEY"
LIVE = ("open", "awaiting_code")

# Outbound limits. The provider accepts a bounded number of sends per
# `context_token` and the token itself ages out; both rejections arrive as
# ret=-2, so these are our own accounting, not provider detection. Measured on
# the live account: a 19.4 h-old token still sent, a 43.4 h-old one was
# rejected, and the 10th accepted send is the last one.
WINDOW_SENDS = 10
WINDOW_TTL_SECONDS = 24 * 60 * 60
# A queued row stays eligible for redelivery up to 24 h so channel-local
# replies parked during a closed window (`blocked_on_context`) drain in order on
# the recipient's next inbound instead of spilling to Telegram; after 24 h
# `claim` retires the row as `expired` (`outbox_stale`) so a reply cannot
# surface a week late.
OUTBOX_TTL_SECONDS = 24 * 60 * 60
# A gateway-tracked notice (the row carries a `delivery_id`) may wait much
# longer: a recipient can stay silent for days, and the next inbound is the only
# thing that reopens the window, so expiring at 24 h loses the notice outright.
# The queue stays bounded by the per-peer cap.
GATEWAY_OUTBOX_TTL_SECONDS = 7 * 24 * 60 * 60
OUTBOX_ATTEMPTS = 5
OUTBOX_CAP = 100
RETRY_BASE_SECONDS = 30
RETRY_MAX_SECONDS = 600
UNSENT = ("pending", "leased", "blocked_on_context")
TERMINAL_QR = {
    "expired": "QR expired. Start again.",
    "verify_code_blocked": "WeChat PIN blocked. Start again.",
    "binded_redirect": "ClawBot already bound elsewhere; no credentials reused",
    "unknown": "Unknown WeChat login state",
    "provider_error": "WeChat provider request failed",
}


class ChannelError(Exception):
    def __init__(self, status, detail):
        self.status = status
        self.detail = detail


@dataclass
class NotifyResult:
    """What one proactive enqueue actually achieved.

    `queued` means a row was written as `pending` and will be sent at the next
    drain. `deferred` means the current inbound token cannot deliver right now
    (quota spent, token aged out, or no token yet): when `queued=True` (default
    no-fallback mode), the row was still parked in `blocked_on_context` for
    redelivery on the next inbound; when `queued=False` (fallback enabled), no
    row was written so the gateway can try the other bound channel without
    duplicating. `unavailable` means there is no active account/peer, live
    bridge (when required), or room in the queue. `delivery_recorded` is True
    when `notify_user` already handled `gateway_delivery` persistence inside
    the outbox transaction.
    """

    status: str
    window: str | None = None
    reason: str | None = None
    queued: bool = False
    recipient: str | None = None
    chunk_count: int = 0
    delivery_recorded: bool = False

    def __bool__(self):
        return self.status == "queued"

    def to_dict(self):
        payload = {"status": self.status, "window": self.window}
        if self.reason:
            payload["reason"] = self.reason
        return payload


def lock_channel(db):
    db.execute(text("SELECT pg_advisory_xact_lock(4400, 1)"))


def operator_ok(token):
    """The relay's deployment key. Unset means every bridge route is closed."""
    key = os.environ.get(WECHAT_BRIDGE_KEY, "").strip()
    if not isinstance(token, str) or not token or not key:
        return False
    return hmac.compare_digest(key.encode(), token.encode())


def own_account(db, user_id):
    return db.scalar(select(Account).where(Account.user_id == user_id))


def account_by_id(db, account_id, *, active=True, for_update=False):
    stmt = select(Account).where(Account.account == account_id)
    if for_update:
        stmt = stmt.with_for_update()
    row = db.scalar(stmt) if account_id else None
    if active and (row is None or row.status != "active"):
        raise ChannelError(404, "Unknown WeChat account")
    return row


def bind_action(returned_bot_id, returned_owner, own_account_id, caller):
    """What one confirmed QR exchange does with the caller's account.

    `returned_owner` is the user who owns `returned_bot_id` today, `own_account_id`
    the caller's current account (if any), and `caller` the authenticated user.
    """
    if returned_owner is not None and returned_owner != caller:
        return "reject"
    if returned_bot_id and returned_bot_id == own_account_id:
        return "rotate"
    return "replace" if own_account_id else "create"


def admitted(user_id):
    return request_admitted(user_id, None)["admitted"]


def judge_code(code_hash, expires, attempts, value, now):
    if not isinstance(code_hash, str) or not isinstance(expires, int) or expires <= now:
        return "expired"
    if not isinstance(attempts, int) or attempts >= CODE_ATTEMPTS:
        return "blocked"
    candidate = digest(value or "")
    if len(code_hash) == len(candidate) and hmac.compare_digest(code_hash, candidate):
        return "ok"
    return "blocked" if attempts + 1 >= CODE_ATTEMPTS else "retry"


def generation_gate(message_id, generation):
    return isinstance(message_id, str) and bool(generation) and message_id.startswith(
        f"msg_evt_wc_{generation}_")


def outbox_ids(key, count):
    return [digest(f"{key}:{index}") for index in range(count)]


def _require_admitted(user_id):
    if not admitted(user_id):
        raise ChannelError(403, "This account is not admitted")


def binding_is_live(status, expires, now):
    return status in LIVE and isinstance(expires, int) and expires > now


def live_binding(db, user_id, now=None):
    if now is None:
        now = int(time.time())
    return db.scalar(select(Binding).where(
        Binding.user_id == user_id, Binding.status.in_(LIVE), Binding.expires > now))


def expire_stale_open(db, user_id, now):
    """Drop this caller's expired rows that still occupy wechat_binding_one_live."""
    db.execute(update(Binding).where(
        Binding.user_id == user_id, Binding.status.in_(LIVE), Binding.expires <= now,
    ).values(status="expired", code_hash=None))


def peer_for_user(db, user_id):
    return db.scalar(select(Peer).where(Peer.user_id == user_id))


def peer_key(db, account, peer):
    return db.scalar(select(Peer).where(Peer.account == account, Peer.peer == peer))


def peer_blockers(db, user_id):
    """Everything the user's own execution environment needs before a bind."""
    missing = []
    node = db.scalar(select(Node).where(Node.user_id == user_id, Node.name == "default"))
    if node is None or not node.enabled:
        missing.append("No enabled default node")
    else:
        if not (node.work_dir or "").strip():
            missing.append("Default node has no work directory")
        if not ((node.vm_name or "").strip() or (node.ec2_instance_id or "").strip()):
            missing.append("Default node has no connection")
        if (node.auth_mode or "relay") == "subscription":
            if not (node.api_token or "").strip():
                missing.append("Default node has no credentials")
    enabled = db.scalar(select(func.count()).select_from(Bot).where(
        Bot.user_id == user_id, Bot.enabled.is_(True)))
    if not enabled:
        missing.append("No enabled bot")
    return missing


def preflight(db, user_id):
    _require_admitted(user_id)
    if live_binding(db, user_id):
        raise ChannelError(409, "A binding session is already open")
    missing = peer_blockers(db, user_id)
    if missing:
        raise ChannelError(409, "; ".join(missing))


def _binding_for(db, user_id, session_id):
    row = db.scalar(select(Binding).where(
        Binding.binding_id == session_id, Binding.user_id == user_id).with_for_update())
    if not row:
        raise ChannelError(404, "Unknown binding session")
    return row


def _wipe_peer_rows(db, account, peer):
    db.execute(delete(Context).where(Context.account == account, Context.peer == peer))
    db.execute(delete(Outbox).where(Outbox.account == account, Outbox.peer == peer))


def _cancel_live(db, user_id, keep=None):
    """Cancel this caller's other live sessions; another user's stay untouched."""
    stmt = update(Binding).where(Binding.user_id == user_id, Binding.status.in_(LIVE))
    if keep:
        stmt = stmt.where(Binding.binding_id != keep)
    db.execute(stmt.values(status="cancelled", code_hash=None))


def stop_account_if_idle(db, account):
    if not account or account.status != "active":
        return
    active = db.scalar(select(func.count()).select_from(Peer).where(
        Peer.account == account.account, Peer.status == "active"))
    waiting = db.scalar(select(func.count()).select_from(Binding).where(
        Binding.account == account.account, Binding.status == "awaiting_code"))
    if active or waiting:
        return
    account.status = "revoked"
    account.bot_token = None


def _replace_account(db, user_id, bot_id, token, base, keep):
    """Replace only the caller's own accounts and their peer rows."""
    _cancel_live(db, user_id, keep)
    for old in db.scalars(select(Account).where(Account.user_id == user_id)).all():
        db.execute(delete(Context).where(Context.account == old.account))
        db.execute(delete(Outbox).where(Outbox.account == old.account))
        db.execute(delete(Inbound).where(Inbound.account == old.account))
        db.execute(delete(Peer).where(Peer.account == old.account))
        db.delete(old)
        db.flush()
    row = Account(account=bot_id, user_id=user_id, status="active", bot_token=token, base_url=base)
    db.add(row)
    db.flush()
    return row


def _rotate_account(account, token, base):
    account.bot_token = token
    account.base_url = base
    account.status = "active"


def _local_tokens(account):
    """The caller's own active bot token a rebind may re-attach. Never logged."""
    if not account or account.status != "active":
        return []
    return [account.bot_token] if account.bot_token else []


def _fetch_qr(local_tokens=()):
    import httpx

    try:
        return provider.qr_start(local_tokens=local_tokens)
    except (provider.ProviderError, httpx.HTTPError, ValueError):
        logger.warning("wechat qr start failed")
        raise ChannelError(502, "WeChat provider request failed") from None


def start(user_id):
    with get_db() as db:
        now = int(time.time())
        lock_channel(db)
        expire_stale_open(db, user_id, now)
        preflight(db, user_id)
        local_tokens = _local_tokens(own_account(db, user_id))
    qr = _fetch_qr(local_tokens)
    binding_id = secrets.token_urlsafe(24)
    try:
        with get_db() as db:
            now = int(time.time())
            lock_channel(db)
            expire_stale_open(db, user_id, now)
            preflight(db, user_id)
            db.add(Binding(binding_id=binding_id, user_id=user_id, qrcode=qr["qrcode"],
                           base_url=qr["base"], attempts=0, expires=now + QR_TTL,
                           status="open"))
            db.flush()
    except IntegrityError:
        raise ChannelError(409, "A binding session is already open") from None
    return {"session_id": binding_id, "qrcode": qr["image"], "status": "open"}


def poll(user_id, session_id, pin=None):
    _require_admitted(user_id)
    with get_db() as db:
        lock_channel(db)
        binding = _binding_for(db, user_id, session_id)
        if binding.status == "awaiting_code":
            return {"status": "awaiting_code", "peer": binding.peer}
        if binding.status != "open":
            return {"status": binding.status}
        if binding.expires <= int(time.time()):
            binding.status = "expired"
            binding.code_hash = None
            stop_account_if_idle(db, own_account(db, user_id))
            return {"status": "expired", "detail": TERMINAL_QR["expired"]}
        qrcode, base = binding.qrcode, binding.base_url
    result = _read_provider_values(qrcode, base, pin)
    with get_db() as db:
        lock_channel(db)
        binding = _binding_for(db, user_id, session_id)
        if binding.status != "open":
            return {"status": binding.status, "peer": binding.peer}
        return _apply_qr(db, user_id, binding, result)


def _read_provider_values(qrcode, base, pin):
    try:
        return provider.qr_status(qrcode, base, pin)
    except ValueError:
        return {"state": "unknown", "base": base}


def _apply_qr(db, user_id, binding, result):
    state = result.get("state")
    if state == "scaned_but_redirect" and result.get("base"):
        binding.base_url = result["base"]
        return {"status": "scaned"}
    if state in {"wait", "scaned", "need_verifycode"}:
        return {"status": state}
    if state == "confirmed":
        return confirm(db, user_id, binding, result)
    binding.status = "expired" if state == "expired" else "failed"
    binding.code_hash = None
    stop_account_if_idle(db, own_account(db, user_id))
    detail = TERMINAL_QR.get(state, TERMINAL_QR["unknown"])
    return {"status": state or "unknown", "detail": detail}


def confirm(db, user_id, binding, result):
    bot_id = result.get("account") or ""
    token = result.get("bot_token") or ""
    base = result.get("baseurl") or ""
    sender = result.get("peer") or ""
    if not bot_id or not token or not sender or not base:
        binding.status = "failed"
        return {"status": "rejected", "detail": "Provider confirmation was incomplete"}
    own = own_account(db, user_id)
    holder = account_by_id(db, bot_id, active=False)
    if own is None and holder is not None and holder.user_id == user_id:
        own = holder
    action = bind_action(bot_id, holder.user_id if holder else None,
                         own.account if own else None, user_id)
    if action == "reject":
        binding.status = "failed"
        binding.code_hash = None
        return {"status": "rejected", "detail": "This WeChat bot belongs to another user."}
    if _sender_taken(db, sender, user_id, binding.binding_id):
        binding.status = "failed"
        binding.code_hash = None
        return {"status": "rejected", "detail": "This WeChat account is already bound."}
    if action == "rotate":
        _rotate_account(own, token, base)
        account = own
    else:
        account = _replace_account(db, user_id, bot_id, token, base, binding.binding_id)
    code = f"{secrets.randbelow(1000000):06d}"
    binding.account = account.account
    binding.peer = sender
    binding.code_hash = digest(code)
    binding.attempts = 0
    binding.expires = int(time.time()) + CODE_TTL
    binding.status = "awaiting_code"
    return {"status": "confirmed", "code": code, "peer": sender}


def cancel(user_id, session_id):
    _require_admitted(user_id)
    with get_db() as db:
        lock_channel(db)
        binding = _binding_for(db, user_id, session_id)
        if binding.status in LIVE:
            binding.status = "cancelled"
            binding.code_hash = None
            stop_account_if_idle(db, own_account(db, user_id))
        return {"status": binding.status}


def _note(db, account, peer_id, message, now):
    row = peer_key(db, account.account, peer_id)
    if row:
        row.last_error = message
        row.last_error_at = now
    else:
        account.last_error = message


def _clear_send_error(db, account, peer_id):
    """Drop a stale send error once the channel proves itself again."""
    row = peer_key(db, account.account, peer_id)
    if row and (row.last_error or "").startswith(("send_", "outbox_", "window_")):
        row.last_error = None
        row.last_error_at = None


def activate(db, account, binding):
    sender = binding.peer
    current = db.scalar(select(Peer).where(Peer.peer == sender, Peer.status == "active"))
    if current and current.user_id != binding.user_id:
        return False
    owner_row = peer_for_user(db, binding.user_id)
    victims = []
    for row in (current, owner_row):
        if row is not None and row not in victims:
            victims.append(row)
    for row in victims:
        _wipe_peer_rows(db, row.account, row.peer)
        db.delete(row)
    db.flush()
    db.add(Peer(account=account.account, peer=sender, user_id=binding.user_id, status="active",
                generation=secrets.token_hex(16)))
    binding.status = "confirmed"
    binding.code_hash = None
    return True


def _sender_taken(db, sender, user_id, binding_id):
    """Reject a sender another user already holds or is confirming."""
    other = db.scalar(select(Binding.binding_id).where(
        Binding.peer == sender, Binding.status == "awaiting_code", Binding.binding_id != binding_id))
    held = db.scalar(select(Peer).where(Peer.peer == sender, Peer.status == "active"))
    return bool(other) or bool(held and held.user_id != user_id)


def _consume_code(db, account, binding, text, now, peer, message_id):
    verdict = judge_code(binding.code_hash, binding.expires, binding.attempts or 0, text.strip(), now)
    if verdict == "ok":
        if activate(db, account, binding):
            notice = "Binding confirmed."
        else:
            binding.status = "failed"
            binding.code_hash = None
            notice = "This WeChat account is already bound."
    elif verdict == "expired":
        binding.status = "expired"
        binding.code_hash = None
        stop_account_if_idle(db, account)
        notice = "Binding code invalid or expired. Start a new login."
    else:
        binding.attempts = (binding.attempts or 0) + 1
        if verdict == "blocked":
            binding.status = "failed"
            binding.code_hash = None
            stop_account_if_idle(db, account)
        notice = "Binding code invalid or expired. Start a new login."
    enqueue(db, account, peer, notice, digest(f"{binding.binding_id}:{message_id}"), binding.user_id)
    return {"result": "notice"}


def context_for(db, account, peer):
    return db.scalar(select(Context).filter_by(account=account.account, peer=peer))


def _remember_context(db, account, peer, owner, context_token):
    if not context_token:
        return
    context = context_for(db, account, peer)
    if not context:
        context = Context(key=secrets.token_hex(16), account=account.account, peer=peer, user_id=owner)
        db.add(context)
    context.user_id = owner
    context.context_token = context_token
    # A new token carries a fresh allowance and restarts its lifetime. The mint
    # time is stored explicitly because `updated_at_unix` also moves on every
    # accepted send below, which would keep pushing the 24 h mark forward.
    context.sent_count = 0
    now_ms = get_unix_timestamp()
    context.token_minted_at_unix = now_ms
    touched = set()
    for row in db.scalars(select(Outbox).filter_by(account=account.account, peer=peer, status="blocked_on_context")):
        if _deadline_passed(row, now_ms):
            row.status = "expired"
            row.last_error = "outbox_stale"
        else:
            row.status = "pending"
            row.last_error = None
            row.error_code = None
        if row.delivery_id:
            touched.add(row.delivery_id)
    if touched:
        _sync_delivery_ids(db, touched, now_ms)
    _clear_send_error(db, account, peer)


def _quote_context(db, account, owner, peer, quote):
    """Resolve one inbound `quote` payload into shared `QuoteContext`.

    Stored rows are only read through `(account, peer, user_id)`, so a quote id
    from another peer or another user resolves to nothing. Inline content the
    bridge forwarded wins as a fallback when the row is gone; a quote that
    cannot be resolved at all becomes the explicit unresolved placeholder.
    """
    from storage.service.inbound_quote import QuoteContext, resolve_partial_quote

    if not quote:
        return None
    text = (quote.get("text") or "").strip()
    title = (quote.get("title") or "").strip()
    media_kind = quote.get("media_kind")
    media_name = quote.get("media_name")
    partial = quote.get("partial_text")
    svr_id = quote.get("svr_id")
    svr_id = str(svr_id).strip() if svr_id is not None else ""
    sender, full = None, ""
    if svr_id:
        sent = db.scalar(select(Outbox).filter_by(
            account=account.account, peer=peer, provider_message_id=svr_id, user_id=owner))
        if sent is not None:
            sender, full = "assistant", sent.text or ""
        else:
            received = db.scalar(select(Inbound).filter_by(
                account=account.account, message_id=svr_id, peer=peer, user_id=owner))
            if received is not None:
                sender, full = "you", received.quote_text or ""
                media_kind = media_kind or received.media_kind
                media_name = media_name or received.media_name
    if not full:
        if text and title and title != text:
            full = f"{title} | {text}"
        else:
            full = text or title
    if partial and full:
        resolved = resolve_partial_quote(full, partial)
        if resolved:
            full = resolved
    if not full and not media_kind:
        return QuoteContext(unresolved=True) if svr_id else None
    return QuoteContext(text=full, sender=sender, media_kind=media_kind, media_name=media_name)


def _media_caption(text, images, files, language):
    """The typed text, or a localized default caption for a captionless media message."""
    if (text or "").strip():
        return text
    if images:
        return notice_text.notice("media_image", language)
    if files:
        return notice_text.notice("media_file", language)
    return ""


async def _inbound_media(media_handler, user_id, chat, items):
    """`(image_paths, file_paths, transcript, voice, notices)` for one message."""
    if not items:
        return [], [], None, None, []
    if media_handler is None:
        return [], [], None, None, ["Attachments are not supported right now."]
    try:
        images, files, transcript, voice, notices = await media_handler(
            user_id=user_id, chat=chat, items=items)
    except Exception as exc:
        # The descriptors carry CDN URLs and AES keys; loguru's default
        # diagnose=True would dump them, so log only the exception type.
        logger.error("wechat inbound media failed: {}", type(exc).__name__)
        return [], [], None, None, ["Could not download that attachment from WeChat. Nothing was saved."]
    images = list(images or [])
    files = list(files or [])
    transcript = transcript if isinstance(transcript, str) and transcript.strip() else None
    voice = voice if isinstance(voice, dict) and (
        voice.get("take_id")
        or (isinstance(voice.get("takes"), list) and voice["takes"])
    ) else None
    notices = [notice for notice in (notices or []) if notice]
    if not (images or files or transcript or notices):
        notices = ["Could not download that attachment from WeChat. Nothing was saved."]
    return images, files, transcript, voice, notices


async def inbound(db, account, message_id, peer, text, context_token, media,
                  media_kind=None, media_name=None, quote=None, media_items=None,
                  media_handler=None):
    from storage.dto.chat import Chat
    from storage.repository import chat as chat_repo
    from storage.service import chat as chats
    from storage.service import entry_chat as entry_chat_service
    from storage.service.inbound_quote import format_quoted_message
    from storage.service.inbound_route import (
        resolve_todo_route, usage_notice, validate_tag_route,
    )
    from storage.service.checkin_inbound import handle_checkin_inbound, is_checkin_command
    from storage.service.reply_route import split_inbound_route
    from storage.util import get_utc_iso8601_timestamp

    gateway_notices = []

    def record_inbound(content, *, images=None, files=None, voice=None, reply_route=None):
        try:
            entry_chat_service.record_inbound_sync(
                active.user_id,
                content=content or "",
                source="gateway",
                external_id=f"wechat:{account.account}:{message_id}",
                images=images,
                files=files,
                voice=voice,
                reply_route=reply_route,
                delivery=entry_chat_service.delivery_payload("received"),
            )
        except Exception:
            logger.exception("wechat entry inbound record failed user_id={}", active.user_id)

    def queue_notice(text_value):
        if text_value:
            gateway_notices.append({
                "user_id": active.user_id,
                "text": text_value,
                "message_type": "route_notice",
            })

    lock_channel(db)
    if db.scalar(select(Inbound.message_id).filter_by(
            account=account.account, message_id=message_id)) is not None:
        return {"result": "duplicate"}
    now = int(time.time())
    recent = db.scalar(select(func.count()).select_from(Inbound).where(
        Inbound.account == account.account, Inbound.peer == peer,
        Inbound.created_at_unix >= (now - 60) * 1000))
    active = peer_key(db, account.account, peer)
    waiting = db.scalar(select(Binding).where(
        Binding.account == account.account, Binding.peer == peer, Binding.status == "awaiting_code",
    ).with_for_update())
    if waiting:
        owner = waiting.user_id
    elif active and active.status == "active":
        owner = active.user_id
    else:
        owner = account.user_id
    receipt = Inbound(account=account.account, message_id=message_id, peer=peer, user_id=owner)
    db.add(receipt)
    if recent >= 30:
        return {"result": "rate_limited"}
    _remember_context(db, account, peer, owner, context_token)
    if waiting:
        return _consume_code(db, account, waiting, text or "", now, peer, message_id)
    if not active or active.status != "active":
        enqueue(db, account, peer, REFUSAL, digest(f"refuse:{message_id}"), account.user_id)
        return {"result": "notice"}
    if not admitted(active.user_id):
        # The fixed notice is owned by the account so the claim path, which
        # drops a de-admitted peer's rows, can still deliver it.
        enqueue(db, account, peer, NOT_APPROVED, digest(f"denied:{message_id}"), account.user_id)
        return {"result": "notice"}
    language = user_pref_service.get_language(active.user_id)
    if is_checkin_command(text):
        reply = await handle_checkin_inbound(active.user_id, text)
        record_inbound(text or "")
        queue_notice(reply)
        return {"result": "notice", "gateway_notices": gateway_notices}
    # Only an active, admitted peer's own text is stored for future quotes: a
    # binding PIN, a stranger's message, or a not-admitted row never lands here.
    receipt.quote_text = (text or "") or None
    receipt.media_kind = media_kind
    receipt.media_name = media_name
    event = digest(f"{active.generation}:{message_id}")
    media_items = [item for item in (media_items or []) if isinstance(item, dict)]
    text_value = text or ""
    if not media_items and (media or not text_value.strip()) and not (
            media_kind == "voice" and text_value.strip()):
        # A voice item without a CDN descriptor keeps its client transcript.
        enqueue(db, account, peer, "Text messages only for now.", event, active.user_id)
        record_inbound(
            text_value or (f"[{media_kind}]" if media_kind else ""),
            reply_route=None,
        )
        return {"result": "notice"}
    quote_context = _quote_context(db, account, active.user_id, peer, quote)
    reset_command = text_value.strip() in {"/clear", "/new"}
    if reset_command:
        from storage.service.reply_route import InboundRoute
        route = InboundRoute(None, None, text_value)
    else:
        route = split_inbound_route(text_value, skip_leading_quotes=True)
    has_voice = any(item.get("kind") == "voice" for item in media_items)
    route_body = route.body if route.kind else text_value
    defer_empty = has_voice and route.kind in ("chat", "todo", "tag") and not route_body.strip()
    target = None
    notice = None
    reply_route = None
    normalized_tag = None
    reset = False
    if route.kind == "chat":
        reply_route = {"kind": "chat", "chat_id": route.ref}
        if not defer_empty and not route_body.strip():
            notice = f"Usage: /{route.ref} <message>"
        else:
            target = await chat_repo.get_chat(active.user_id, route.ref)
            if target is None:
                notice = notice_text.notice(
                    "route_chat_not_found", language, chat_id=route.ref)
    elif route.kind == "todo":
        reply_route = {"kind": "todo", "todo_id": route.ref}
        if not defer_empty and not route_body.strip():
            notice = usage_notice(route.ref)
        else:
            target, notice = await resolve_todo_route(active.user_id, route.ref)
    elif route.kind == "tag":
        normalized_tag, tag_notice = validate_tag_route(active.user_id, route.ref)
        if normalized_tag:
            reply_route = {"kind": "manager", "manager_identity": normalized_tag}
        if tag_notice:
            notice = tag_notice
        elif not defer_empty and not route_body.strip():
            notice = notice_text.notice("tag_usage", language, tag=normalized_tag)
        elif not defer_empty:
            target = await chats.ensure_manager_session(active.user_id, normalized_tag)
    else:
        reset = reset_command
        if not reset:
            target = chat_repo.find_latest_chat_by_role(active.user_id, "manager")

    if notice is not None:
        record_inbound(text_value or (f"[{media_kind}]" if media_kind else ""),
                       reply_route=reply_route)
        queue_notice(notice)
        return {"result": "notice", "gateway_notices": gateway_notices}

    images, files, transcript, voice, notices = await _inbound_media(
        media_handler, active.user_id, target, media_items)
    for item in notices:
        queue_notice(item)
    if transcript:
        receipt.quote_text = transcript
    if route.kind:
        body = route_body
        if transcript:
            body = f"{body}\n\n{transcript}" if body.strip() else transcript
    else:
        if transcript:
            body = f"{text_value}\n\n{transcript}" if text_value.strip() else transcript
        elif media_items:
            body = _media_caption(text_value, images, files, language)
        else:
            body = text_value

    if route.kind is None and transcript and not text_value.strip():
        parsed = split_inbound_route(body, skip_leading_quotes=False)
        if parsed.kind:
            route = parsed
            route_body = parsed.body
            body = route_body
            has_voice = True
            target = None
            notice = None
            reply_route = None
            normalized_tag = None
            if route.kind == "chat":
                reply_route = {"kind": "chat", "chat_id": route.ref}
                if not route_body.strip():
                    notice = f"Usage: /{route.ref} <message>"
                else:
                    target = await chat_repo.get_chat(active.user_id, route.ref)
                    if target is None:
                        notice = notice_text.notice(
                            "route_chat_not_found", language, chat_id=route.ref)
            elif route.kind == "todo":
                reply_route = {"kind": "todo", "todo_id": route.ref}
                if not route_body.strip():
                    notice = usage_notice(route.ref)
                else:
                    target, notice = await resolve_todo_route(active.user_id, route.ref)
            else:
                normalized_tag, tag_notice = validate_tag_route(active.user_id, route.ref)
                if normalized_tag:
                    reply_route = {"kind": "manager", "manager_identity": normalized_tag}
                if tag_notice:
                    notice = tag_notice
                elif not route_body.strip():
                    notice = notice_text.notice("tag_usage", language, tag=normalized_tag)
                else:
                    target = await chats.ensure_manager_session(active.user_id, normalized_tag)

    if route.kind == "tag" and target is None and notice is None:
        if not body.strip():
            notice = notice_text.notice("tag_usage", language, tag=normalized_tag)
        elif normalized_tag:
            target = await chats.ensure_manager_session(active.user_id, normalized_tag)
    if route.kind in ("chat", "todo") and notice is None and not body.strip():
        notice = usage_notice(route.ref) if route.kind == "todo" else f"Usage: /{route.ref} <message>"

    entry_content = text_value if text_value.strip() else (
        transcript or _media_caption(text_value, images, files, language)
    )
    if notice is not None:
        record_inbound(
            entry_content, images=images or None, files=files or None,
            voice=voice, reply_route=reply_route,
        )
        queue_notice(notice)
        return {"result": "notice", "gateway_notices": gateway_notices}

    if route.kind:
        record_inbound(
            entry_content, images=images or None, files=files or None,
            voice=voice, reply_route=reply_route,
        )
        try:
            accepted = await chats.accept_user_message(
                active.user_id, target, format_quoted_message(body, quote_context),
                images=images or None, files=files or None, voice=voice,
                source="wechat", human_reply=True, session=db,
                event_id=f"wc_{active.generation}_{event}")
            if not accepted.already_running:
                receipt.enqueue_chat = accepted.chat.id
                receipt.enqueue_seq = accepted.chat.run_seq
            # The P4 crossing notice runs after this transaction commits,
            # never inside it (todo 4648 P4).
            return {"result": "accepted", "chat_id": accepted.chat.id}
        except chats.resume_gate.ChatReadOnly:
            notice = "This conversation is read-only. Send /clear to start a new one."
        except vm_service.ChatDispatchDisabled as exc:
            notice = f"Chat messages cannot be delivered: {exc}."
        queue_notice(notice)
        return {"result": "notice", "gateway_notices": gateway_notices}

    if reset:
        timestamp = get_utc_iso8601_timestamp()
        chat = Chat(id=chats.new_chat_id(active.user_id), role="manager",
                    manager_identity="general", messages=[],
                    create_time=timestamp, update_time=timestamp, running=False)
        chat_repo._insert_chat_sync(active.user_id, chat, session=db)
        chat_repo.release_role(active.user_id, "manager", except_chat_id=chat.id,
                               identity="general", session=db)
    else:
        chat = target
        if not chat:
            timestamp = get_utc_iso8601_timestamp()
            chat = Chat(id=chats.new_chat_id(active.user_id), role="manager",
                        manager_identity="general", messages=[],
                        create_time=timestamp, update_time=timestamp, running=False)
            chat_repo._insert_chat_sync(active.user_id, chat, session=db)
            chat_repo.release_role(active.user_id, "manager", except_chat_id=chat.id,
                                   identity="general", session=db)
    record_inbound(
        entry_content, images=images or None, files=files or None,
        voice=voice, reply_route=None,
    )
    if media_items and not (body or "").strip() and not images and not files:
        # Nothing could be attached and there is no text: notices only.
        return {"result": "notice", "gateway_notices": gateway_notices}
    try:
        accepted = await chats.accept_user_message(
            active.user_id, chat,
            "load manager skill" if reset else format_quoted_message(body, quote_context),
            images=images or None, files=files or None, voice=voice,
            role="manager", source=None if reset else "wechat", human_reply=True, session=db,
            event_id=f"wc_{active.generation}_{event}")
        if not accepted.already_running:
            receipt.enqueue_chat = accepted.chat.id
            receipt.enqueue_seq = accepted.chat.run_seq
        if not reset:
            return {"result": "accepted", "chat_id": accepted.chat.id}
        notice = "Started a new manager conversation."
    except chats.resume_gate.ChatReadOnly:
        notice = "This conversation is read-only. Send /clear to start a new one."
    except vm_service.ChatDispatchDisabled as exc:
        notice = (
            f"Chat messages cannot be delivered: {exc}. "
            "Send /clear to start a new manager conversation on the default node."
        )
    queue_notice(notice)
    return {"result": "notice", "gateway_notices": gateway_notices}


async def deliver_gateway_notices(notices):
    """Send post-commit route/media notices through the single gateway exit."""
    if not notices:
        return
    from storage.service import gateway as gateway_service

    for notice in notices:
        if not isinstance(notice, dict):
            continue
        user_id = notice.get("user_id")
        text = notice.get("text")
        if not user_id or not text:
            continue
        try:
            await asyncio.to_thread(
                gateway_service.send,
                user_id,
                text,
                message_type=notice.get("message_type") or "route_notice",
                channel="wechat",
            )
        except Exception:
            logger.exception("wechat gateway notice failed user_id={}", user_id)


async def deliver_receipt(account, message_id):
    from storage.repository import chat as chat_repo
    from storage.service.chat import send_chat_message

    with get_db() as db:
        receipt = db.get(Inbound, (account, message_id))
        if not receipt or not receipt.enqueue_chat or not receipt.user_id:
            return
        chat_id = receipt.enqueue_chat
        run_seq = receipt.enqueue_seq
        user_id = receipt.user_id
        chat = await chat_repo.get_chat(user_id, chat_id)
        send_chat_message(
            chat_id, user_id=user_id, run_seq=run_seq,
            role=getattr(chat, "role", None), skill=getattr(chat, "skill", None),
            trace_id=getattr(chat, "trace_id", None), work_dir=getattr(chat, "work_dir", None),
        )
        receipt.enqueue_chat = None


async def notice_handoff_crossing(account, message_id, chat_id):
    """Post-commit P4 crossing notice for one accepted WeChat destination chat.

    WeChat accepts inside the inbound transaction, so the shared accept path
    skips its own notice; this runs after that commit and resolves the gate
    itself (todo 4648 P4). Best effort: the message is already accepted, so a
    notice failure must never turn the bridge call into an error.
    """
    from storage.repository import chat as chat_repo
    from storage.service import chat as chats

    if not chat_id:
        return
    try:
        with get_db() as db:
            receipt = db.get(Inbound, (account, message_id))
            user_id = receipt.user_id if receipt is not None else None
        if not user_id:
            return
        chat = await chat_repo.get_chat(user_id, chat_id)
        if chat is not None:
            chats.maybe_notice_handoff_crossing(user_id, chat, user_facing=True)
    except Exception:
        logger.exception("wechat handoff notice failed chat_id={}", chat_id)


def outbox_ttl_seconds(delivery_id):
    """Redelivery TTL for one queued row.

    A gateway-tracked notice (`delivery_id` set) keeps the long TTL; a
    channel-protocol auto reply (no `delivery_id`) keeps the short one.
    """
    return GATEWAY_OUTBOX_TTL_SECONDS if delivery_id else OUTBOX_TTL_SECONDS


def outbox_deadline(row):
    """When a queued notice stops being worth delivering, or ``None`` if unknown.

    `row.created_at_unix` is the platform's millisecond column.
    """
    created_at_unix = getattr(row, "created_at_unix", None)
    if not isinstance(created_at_unix, int):
        return None
    ttl = outbox_ttl_seconds(getattr(row, "delivery_id", None))
    return created_at_unix + ttl * 1000


def _deadline_passed(row, now_ms):
    deadline = outbox_deadline(row)
    return deadline is not None and now_ms >= deadline


def window_state(token_minted_at_unix, sent_count, now_ms):
    """Deliverability of one inbound token: ``fresh``, ``quota``, or ``expired``.

    `token_minted_at_unix` is the millisecond moment the peer's inbound minted
    the token, never the row's `updated_at_unix` (an accepted send restamps
    that). Both provider limits surface as the same `ret=-2`, so this is
    accounting, not detection.
    """
    if not isinstance(token_minted_at_unix, int):
        return "expired"
    if now_ms - token_minted_at_unix >= WINDOW_TTL_SECONDS * 1000:
        return "expired"
    count = sent_count if isinstance(sent_count, int) else 0
    return "quota" if count >= WINDOW_SENDS else "fresh"


def context_window(context, now_ms):
    """`window_state` for one stored context, or ``none`` when there is none."""
    if context is None or not context.context_token:
        return "none"
    return window_state(context.token_minted_at_unix, context.sent_count, now_ms)


_WINDOW_REASONS = {
    "quota": "send_blocked:quota",
    "expired": "send_blocked:token_expired",
    "none": "send_blocked:no_context",
}
_WINDOW_DEFERRED = {
    "quota": "deferred:wechat_window(quota)",
    "expired": "deferred:wechat_window(token_expired)",
    "none": "deferred:wechat_window(no_context)",
}


def window_reason(state):
    """The bounded per-peer/per-row reason for an unusable window."""
    return _WINDOW_REASONS.get(state, "send_blocked:context")


def window_deferred(state):
    return _WINDOW_DEFERRED.get(state, "deferred:wechat_window(unavailable)")


def next_sent_count(sent_count):
    count = sent_count if isinstance(sent_count, int) and sent_count > 0 else 0
    return min(WINDOW_SENDS, count + 1)


def retry_delay(attempts):
    """Base 30 s doubling with jitter, so five attempts span minutes, not a minute."""
    delay = min(RETRY_MAX_SECONDS, RETRY_BASE_SECONDS * 2 ** max(0, (attempts or 1) - 1))
    return delay + secrets.randbelow(max(1, delay // 4))


def outbox_state(row, context, now_ms):
    """What one pending row does before any provider call; ``None`` means claim it.

    The row mixes clock units by design: `created_at_unix` and the context's
    `token_minted_at_unix` are milliseconds, while `available` (like the peer
    heartbeat) is whole seconds.
    """
    if _deadline_passed(row, now_ms):
        return "deadline_passed"
    if row.available > now_ms // 1000:
        return "backoff"
    if row.attempts >= OUTBOX_ATTEMPTS:
        return "attempts_exhausted"
    state = context_window(context, now_ms)
    return None if state == "fresh" else state


def _queued_count(db, account, peer):
    return db.scalar(select(func.count()).select_from(Outbox).where(
        Outbox.account == account.account, Outbox.peer == peer, Outbox.status.in_(UNSENT)))


def _make_room(db, account, peer, parts, evict):
    """Keep a peer's queue bounded. Only a user's own reply may evict."""
    queued = _queued_count(db, account, peer)
    if queued + parts <= OUTBOX_CAP:
        return
    if not evict:
        raise ChannelError(429, "Peer outbox full")
    now = int(time.time())
    now_ms = get_unix_timestamp()
    evicted = 0
    touched = set()
    for row in db.scalars(select(Outbox).where(
            Outbox.account == account.account, Outbox.peer == peer,
            Outbox.status.in_(("pending", "blocked_on_context"))).order_by(Outbox.seq)):
        if queued + parts <= OUTBOX_CAP:
            break
        row.status = "expired"
        row.last_error = "outbox_evicted"
        row.lease = None
        if row.delivery_id:
            touched.add(row.delivery_id)
        queued -= 1
        evicted += 1
    if touched:
        _sync_delivery_ids(db, touched, now_ms)
    if evicted:
        logger.warning("wechat outbox evicted peer={} rows={}", peer, evicted)
        _note(db, account, peer, "outbox_evicted", now)
    if queued + parts > OUTBOX_CAP:
        raise ChannelError(429, "Peer outbox full")


def enqueue(db, account, peer, body, key, user_id, *, evict=False, delivery_id=None, parts=None):
    """Queue one text for a peer; returns the row status (``None`` on a repeat)."""
    from storage.service.wechat_format import chunks

    parts = list(parts) if parts is not None else chunks(body)
    ids = outbox_ids(key, len(parts))
    if not ids or db.scalar(select(Outbox.seq).filter_by(outbox_id=ids[0])):
        return None
    _make_room(db, account, peer, len(parts), evict)
    state = context_window(context_for(db, account, peer), get_unix_timestamp())
    status = "pending" if state == "fresh" else "blocked_on_context"
    last_error = None if status == "pending" else window_reason(state)
    for outbox_id, part in zip(ids, parts, strict=True):
        db.add(Outbox(account=account.account, peer=peer, user_id=user_id, outbox_id=outbox_id,
                      text=part, status=status, last_error=last_error, delivery_id=delivery_id))
    return status


def _own_status(db, user_id, account):
    binding = live_binding(db, user_id)
    peer = peer_for_user(db, user_id)
    if binding:
        payload = {"status": binding.status}
        if binding.peer:
            payload["peer"] = binding.peer
        return payload
    if peer and peer.status == "active" and account and account.status == "active":
        now_ms = get_unix_timestamp()
        context = context_for(db, account, peer.peer)
        payload = {"status": "active", "peer": peer.peer, "last_error": peer.last_error,
                   "last_error_at": peer.last_error_at}
        payload["outbox"] = dict(db.execute(select(Outbox.status, func.count()).where(
            Outbox.account == account.account, Outbox.peer == peer.peer).group_by(Outbox.status)).all())
        payload["window"] = context_window(context, now_ms)
        payload["sends_in_window"] = (context.sent_count or 0) if context else 0
        payload["blocked"] = payload["outbox"].get("blocked_on_context", 0)
        unsent_at = db.scalar(select(func.min(Outbox.created_at_unix)).where(
            Outbox.account == account.account, Outbox.peer == peer.peer,
            Outbox.status.in_(UNSENT)))
        payload["oldest_unsent_age_seconds"] = (
            (now_ms - unsent_at) // 1000 if isinstance(unsent_at, int) else None)
        last = db.scalar(select(Outbox).where(
            Outbox.account == account.account, Outbox.peer == peer.peer,
            Outbox.last_error.is_not(None)).order_by(Outbox.seq.desc()))
        payload["last_send_error"] = (
            {"code": last.error_code, "reason": last.last_error} if last is not None else None)
        return payload
    if peer:
        return {"status": peer.status, "peer": peer.peer}
    return {"status": "unbound"}


def status(user_id):
    _require_admitted(user_id)
    with get_db() as db:
        lock_channel(db)
        account = own_account(db, user_id)
        payload = _own_status(db, user_id, account)
        if account:
            payload["account_status"] = account.status
            payload["heartbeat"] = account.heartbeat
            payload["last_poll"] = account.last_poll
        return payload


def channel_summary(user_id):
    """Binding inventory for the caller's own peer. No bot token."""
    _require_admitted(user_id)
    now = int(time.time())
    with get_db() as db:
        account = own_account(db, user_id)
        payload = _own_status(db, user_id, account)
        shown = "pending" if payload["status"] in LIVE else payload["status"]
        heartbeat = account.heartbeat if account else None
        last_poll = account.last_poll if account else None
        return {
            "status": shown,
            "account": account.account if account else None,
            "peer": payload.get("peer"),
            "available": bool(
                account and account.status == "active" and bridge_live(heartbeat, now) and shown == "active"),
            "heartbeat_age_seconds": now - heartbeat if isinstance(heartbeat, int) else None,
            "last_poll_age_seconds": now - last_poll if isinstance(last_poll, int) else None,
            "last_error": payload.get("last_error"),
            "outbox": payload.get("outbox") or {},
            "window": payload.get("window"),
            "sends_in_window": payload.get("sends_in_window"),
            "blocked": payload.get("blocked", 0),
            "oldest_unsent_age_seconds": payload.get("oldest_unsent_age_seconds"),
            "last_send_error": payload.get("last_send_error"),
        }


def owner_state(user_id, action):
    if action == "status":
        return channel_summary(user_id)
    if action == "unbind":
        return unbind(user_id)
    raise ChannelError(404, "Unknown channel action")


def peers(user_id):
    _require_admitted(user_id)
    with get_db() as db:
        lock_channel(db)
        account = own_account(db, user_id)
        if not account:
            return {"peers": []}
        rows = db.scalars(select(Peer).where(
            Peer.account == account.account, Peer.user_id == user_id).order_by(Peer.peer))
        return {"peers": [{"account": row.account, "peer": row.peer,
                           "status": row.status, "last_error": row.last_error,
                           "last_error_at": row.last_error_at} for row in rows]}


def revoke_peer(db, account, row):
    _wipe_peer_rows(db, row.account, row.peer)
    row.status = "revoked"
    row.code_hash = None
    db.execute(update(Binding).where(
        Binding.account == account.account, Binding.peer == row.peer, Binding.status.in_(LIVE),
    ).values(status="cancelled", code_hash=None))
    stop_account_if_idle(db, account)


def cancel_caller_live(db, user_id):
    """Cancel this caller's open or awaiting_code rows so bind is not blocked."""
    db.execute(update(Binding).where(
        Binding.user_id == user_id, Binding.status.in_(LIVE),
    ).values(status="cancelled", code_hash=None))


def unbind(user_id):
    _require_admitted(user_id)
    with get_db() as db:
        lock_channel(db)
        account = own_account(db, user_id)
        cancel_caller_live(db, user_id)
        row = peer_for_user(db, user_id)
        if account and row and row.status == "active":
            revoke_peer(db, account, row)
            return {"status": "revoked"}
        if account:
            stop_account_if_idle(db, account)
        return {"status": "unbound"}


def revoke(user_id, peer):
    _require_admitted(user_id)
    with get_db() as db:
        lock_channel(db)
        account = own_account(db, user_id)
        if not account:
            raise ChannelError(404, "Unknown peer")
        row = peer_key(db, account.account, peer)
        if not row or row.user_id != user_id:
            raise ChannelError(404, "Unknown peer")
        if row.status == "active":
            revoke_peer(db, account, row)
        return {"status": row.status, "peer": row.peer, "user_id": row.user_id}


def send(user_id, body):
    _require_admitted(user_id)
    with get_db() as db:
        lock_channel(db)
        account = own_account(db, user_id)
        if not account or account.status != "active":
            raise ChannelError(409, "No active bot")
        row = peer_for_user(db, user_id)
        if not row or row.status != "active":
            raise ChannelError(409, "No active binding")
        state = context_window(context_for(db, account, row.peer), get_unix_timestamp())
        if state != "fresh":
            # A manual send is not queued either: the next inbound would deliver
            # it late, and its own deadline would expire it unused.
            return {"ok": False, "status": "blocked", "window": state}
    from storage.service import gateway as gateway_service

    result = gateway_service.send(
        user_id, body, message_type="manual", channel="wechat",
    )
    if result.ok:
        return {"ok": True, "status": result.status or "queued", "window": "fresh"}
    return {
        "ok": False,
        "status": result.status or "failed",
        "window": result.deferred or result.error or "failed",
    }


WECHAT_BRIDGE_STALE_SECONDS = 300


def bridge_live(heartbeat, now):
    if isinstance(heartbeat, bool) or not isinstance(heartbeat, int):
        return False
    age = now - heartbeat
    return 0 <= age < WECHAT_BRIDGE_STALE_SECONDS


def _notify_target(db, user_id, now, *, lock=True, require_heartbeat=True):
    if lock:
        lock_channel(db)
    account = own_account(db, user_id)
    if not account or account.status != "active":
        return None
    if require_heartbeat and not bridge_live(account.heartbeat, now):
        return None
    row = peer_for_user(db, user_id)
    if not row or row.status != "active":
        return None
    return account, row


def notify_available(user_id, *, require_heartbeat=True):
    try:
        with get_db() as db:
            return _notify_target(
                db, user_id, int(time.time()), lock=False, require_heartbeat=require_heartbeat,
            ) is not None
    except Exception:
        logger.exception("wechat notify availability failed user_id={}", user_id)
        return False


def _record_delivery_inline(db, delivery_record, *, recipient, chunk_count, status, failure_reason):
    """Fail-safe insert of GatewayDeliveryEntity in the same TX as wechat_outbox.

    Flushes outer outbox rows before opening the savepoint so a delivery-log
    error rolls back only the delivery row and never blocks WeChat queueing.
    """
    from storage.entity.gateway_delivery import GatewayDeliveryEntity

    if not delivery_record:
        return False
    db.flush()
    payload = {
        **delivery_record,
        "channel": "wechat",
        "recipient": str(recipient) if recipient is not None and str(recipient) else None,
        "chunk_count": int(chunk_count or 0),
        "status": status,
        "failure_reason": str(failure_reason)[:200] if failure_reason else None,
        "delivered_at_unix": None,
    }
    try:
        with db.begin_nested():
            db.add(GatewayDeliveryEntity(**payload))
            db.flush()
    except Exception:
        logger.exception(
            "gateway delivery inline record failed delivery_id={} user_id={}",
            payload.get("delivery_id"),
            payload.get("user_id"),
        )
    return True


def notify_user(
    user_id,
    text,
    *,
    delivery_id=None,
    delivery_record=None,
    queue_when_blocked=False,
    allow_stale_heartbeat=False,
):
    """Queue a proactive text for this user's peer. No maintainer gate. Never raises.

    When `queue_when_blocked=True` (the default no-fallback mode), a closed
    window still writes `blocked_on_context` rows (redelivery TTL 24 h locally,
    7 d when the row carries a `delivery_id`) so the peer's next
    inbound drains them in order, and `allow_stale_heartbeat=True` lets a brief
    bridge heartbeat gap still queue as `pending`. When `queue_when_blocked=False`
    (explicit fallback enabled), a closed window writes no row so the gateway
    can try the other bound channel without duplicate fan-out. When
    `delivery_record` is provided, the initial `gateway_delivery` row is written
    atomically in the same transaction (isolated by a savepoint after flushing
    outbox rows) so bridge `claim`/`ack` can never observe an outbox row before
    its parent delivery exists.
    """
    if not isinstance(text, str) or not text.strip():
        return NotifyResult("unavailable", reason="empty_text")
    from storage.service.wechat_format import chunks

    parts = chunks(text)
    if not parts:
        return NotifyResult("unavailable", reason="empty_text")
    now = int(time.time())
    now_ms = get_unix_timestamp()
    try:
        with get_db() as db:
            target = _notify_target(db, user_id, now, require_heartbeat=not allow_stale_heartbeat)
            if not target:
                return NotifyResult("unavailable", reason="wechat_unavailable")
            account, row = target
            state = context_window(context_for(db, account, row.peer), now_ms)
            if state != "fresh":
                if not queue_when_blocked:
                    return NotifyResult(
                        "deferred", window=state, reason=window_deferred(state),
                        queued=False, recipient=row.peer, chunk_count=0,
                    )
                enqueue(
                    db, account, row.peer, text, secrets.token_hex(16), row.user_id,
                    delivery_id=delivery_id, parts=parts,
                )
                reason = window_deferred(state)
                recorded = _record_delivery_inline(
                    db,
                    delivery_record,
                    recipient=row.peer,
                    chunk_count=len(parts),
                    status="deferred",
                    failure_reason=reason,
                )
                return NotifyResult(
                    "deferred", window=state, reason=reason,
                    queued=True, recipient=row.peer, chunk_count=len(parts),
                    delivery_recorded=recorded,
                )
            row_status = enqueue(
                db, account, row.peer, text, secrets.token_hex(16), row.user_id,
                delivery_id=delivery_id, parts=parts,
            )
            if row_status == "blocked_on_context":
                reason = window_deferred("expired")
                recorded = _record_delivery_inline(
                    db,
                    delivery_record,
                    recipient=row.peer,
                    chunk_count=len(parts),
                    status="deferred",
                    failure_reason=reason,
                )
                return NotifyResult(
                    "deferred", window="expired", reason=reason,
                    queued=True, recipient=row.peer, chunk_count=len(parts),
                    delivery_recorded=recorded,
                )
            recorded = _record_delivery_inline(
                db,
                delivery_record,
                recipient=row.peer,
                chunk_count=len(parts),
                status="queued",
                failure_reason=None,
            )
            return NotifyResult(
                "queued", window="fresh", queued=True,
                recipient=row.peer, chunk_count=len(parts),
                delivery_recorded=recorded,
            )
    except ChannelError:
        return NotifyResult("unavailable", reason="wechat_outbox_full")
    except Exception:
        logger.exception("wechat notify failed user_id={}", user_id)
        return NotifyResult("unavailable", reason="wechat_error")


def authenticate(token):
    if not operator_ok(token):
        raise ChannelError(401, "Invalid bridge key")


def active_accounts(db):
    """Every active account the operator bridge should poll. Never logged."""
    rows = db.scalars(select(Account).where(Account.status == "active").order_by(Account.account))
    return {"accounts": [{"account": row.account, "base_url": row.base_url or "",
                          "bot_token": row.bot_token or ""} for row in rows]}


def _with_gateway_fields(payload):
    from storage.service import entry_chat

    status, reason = entry_chat.normalize_delivery(
        payload.get("status"), payload.get("failure_reason"))
    payload["gateway_status"] = status
    payload["gateway_failure_reason"] = reason
    return payload


def aggregate_outbox_delivery(rows, now_ms):
    """Aggregate chunked outbox rows sharing a delivery_id into gateway_delivery fields."""
    items = list(rows or ())
    if not items:
        return None
    retry_count = sum(max(0, (getattr(row, "attempts", 0) or 0) - 1) for row in items)
    statuses = [getattr(row, "status", None) for row in items]
    if all(status == "sent" for status in statuses):
        return _with_gateway_fields({
            "status": "sent",
            "provider_code": "0",
            "failure_reason": None,
            "retry_count": retry_count,
            "delivered_at_unix": now_ms,
        })
    for terminal_status, default_reason in (("failed", "send_failed"), ("expired", "outbox_stale")):
        matched = [row for row in items if getattr(row, "status", None) == terminal_status]
        if matched:
            chosen = next(
                (row for row in reversed(matched)
                 if getattr(row, "error_code", None) is not None or getattr(row, "last_error", None)),
                matched[-1],
            )
            code = getattr(chosen, "error_code", None)
            return _with_gateway_fields({
                "status": terminal_status,
                "provider_code": str(code) if code is not None else None,
                "failure_reason": getattr(chosen, "last_error", None) or default_reason,
                "retry_count": retry_count,
                "delivered_at_unix": None,
            })
    blocked = [row for row in items if getattr(row, "status", None) == "blocked_on_context"]
    if blocked:
        chosen = next(
            (row for row in reversed(blocked)
             if getattr(row, "error_code", None) is not None or getattr(row, "last_error", None)),
            blocked[-1],
        )
        code = getattr(chosen, "error_code", None)
        return _with_gateway_fields({
            "status": "deferred",
            "provider_code": str(code) if code is not None else None,
            "failure_reason": getattr(chosen, "last_error", None) or "send_blocked:context",
            "retry_count": retry_count,
            "delivered_at_unix": None,
        })
    errored = next(
        (row for row in reversed(items) if getattr(row, "status", None) != "sent" and (
            getattr(row, "error_code", None) is not None or getattr(row, "last_error", None)
        )),
        None,
    )
    code = getattr(errored, "error_code", None) if errored is not None else None
    return _with_gateway_fields({
        "status": "queued",
        "provider_code": str(code) if code is not None else None,
        "failure_reason": getattr(errored, "last_error", None) if errored is not None else None,
        "retry_count": retry_count,
        "delivered_at_unix": None,
    })


def _sync_delivery_ids(db, delivery_ids, now_ms):
    """Fail-safe write-back from wechat_outbox rows to gateway_delivery and entry.

    Flushes outer outbox/context/peer mutations *before* starting the savepoint
    so a delivery-log failure can never roll back WeChat channel state. Updates
    only plaintext metadata columns via Core UPDATE to avoid decrypt/re-seal
    churn on `content_preview`. The matching entry outbound is updated only by
    its `delivery_id` with gateway-level status/reason; it never creates an
    entry message or moves the entry row timestamp.
    """
    from storage.entity.gateway_delivery import GatewayDeliveryEntity
    from storage.util import get_utc_iso8601_timestamp

    ids = [did for did in delivery_ids if did]
    if not ids:
        return
    aggregated = []
    # Flush outer WeChat mutations before entering the fail-safe savepoint.
    db.flush()
    try:
        with db.begin_nested():
            for did in ids:
                rows = list(db.scalars(select(Outbox).where(Outbox.delivery_id == did)).all())
                agg = aggregate_outbox_delivery(rows, now_ms)
                if agg is None:
                    continue
                user_id = next(
                    (getattr(row, "user_id", None) for row in rows
                     if getattr(row, "user_id", None)),
                    None,
                )
                aggregated.append((user_id, did, agg))
                values = {
                    "status": agg["status"],
                    "provider_code": agg["provider_code"],
                    "failure_reason": agg["failure_reason"],
                    "retry_count": agg["retry_count"],
                    "delivered_at_unix": (
                        func.coalesce(GatewayDeliveryEntity.delivered_at_unix, agg["delivered_at_unix"])
                        if agg["delivered_at_unix"] is not None
                        else None
                    ),
                    "updated_at": get_utc_iso8601_timestamp(),
                    "updated_at_unix": now_ms,
                }
                db.execute(
                    update(GatewayDeliveryEntity)
                    .where(GatewayDeliveryEntity.delivery_id == did)
                    .values(**values)
                )
    except Exception:
        logger.exception("gateway delivery sync failed delivery_ids={}", ids)
    if aggregated:
        try:
            from storage.service import entry_chat
        except Exception:
            logger.exception("entry chat delivery sync import failed")
            return
        for user_id, did, agg in aggregated:
            if not user_id:
                continue
            try:
                entry_chat.update_by_delivery_id_sync(
                    user_id,
                    did,
                    status=agg.get("gateway_status", agg["status"]),
                    failure_reason=agg.get("gateway_failure_reason", agg["failure_reason"]),
                    delivered_at_unix=agg.get("delivered_at_unix"),
                )
            except Exception:
                logger.exception("entry chat delivery writeback failed delivery_id={}", did)


def claim(db, account):
    now = int(time.time())
    now_ms = get_unix_timestamp()
    touched = set()
    # Parked rows are not scanned below, so expire the ones past their own
    # deadline here and sync their gateway_delivery parents. The deadline is
    # per row (gateway notices keep a longer TTL), so it is checked in Python
    # instead of as a single SQL cutoff.
    stale_rows = db.scalars(select(Outbox).where(
        Outbox.account == account.account, Outbox.status == "blocked_on_context",
    ))
    for row in stale_rows:
        if not _deadline_passed(row, now_ms):
            continue
        row.status = "expired"
        row.last_error = "outbox_stale"
        if row.delivery_id:
            touched.add(row.delivery_id)
    rows = db.scalars(select(Outbox).where(
        Outbox.account == account.account, Outbox.status.in_(("pending", "leased"))).order_by(Outbox.seq))
    waiting = set()
    for row in rows:
        if row.peer in waiting:
            continue
        if not admitted(row.user_id):
            row.status = "failed"
            row.last_error = "admission_revoked"
            _note(db, account, row.peer, "admission_revoked", now)
            if row.delivery_id:
                touched.add(row.delivery_id)
            continue
        context = context_for(db, account, row.peer)
        state = outbox_state(row, context, now_ms)
        if state == "backoff":
            waiting.add(row.peer)
            continue
        if state in ("deadline_passed", "attempts_exhausted"):
            row.lease = None
            row.status = "expired" if state == "deadline_passed" else "failed"
            row.last_error = "outbox_stale" if state == "deadline_passed" else "lease_attempts_exhausted"
            _note(db, account, row.peer, row.last_error, now)
            if row.delivery_id:
                touched.add(row.delivery_id)
            continue
        if state is not None:
            # No token yet, or the token's quota/lifetime is spent: park the row
            # without spending a provider call. The next inbound revives it.
            row.status = "blocked_on_context"
            row.last_error = window_reason(state)
            if row.delivery_id:
                touched.add(row.delivery_id)
            continue
        row.lease = secrets.token_hex(16)
        row.status = "leased"
        row.attempts += 1
        row.available = now + 60
        if touched:
            _sync_delivery_ids(db, touched, now_ms)
        return {"item": {"outbox_id": row.outbox_id, "lease": row.lease, "text": row.text,
                         "peer": row.peer, "context_token": context.context_token},
                "window": "fresh"}
    if touched:
        _sync_delivery_ids(db, touched, now_ms)
    return {"item": None, "window": "exhausted" if window_exhausted(db, account) else "fresh"}


def window_exhausted(db, account):
    """Whether any parked row of this account waits on an unusable window."""
    return bool(db.scalar(select(func.count()).select_from(Outbox).where(
        Outbox.account == account.account, Outbox.status == "blocked_on_context",
        Outbox.last_error.in_((_WINDOW_REASONS["quota"], _WINDOW_REASONS["expired"])))))


def send_outcome(code, errmsg):
    """Classify one provider rejection into what the outbox should do.

    `blocked` means a missing, stale, or spent `context_token`: the notice is
    kept, consumes no retry budget, and is delivered after the recipient's next
    inbound refreshes the token. iLink reports a stale token and a malformed
    request as the same `ret=-2`, so `-2 invalid arguments` stays an ordinary
    failure instead of waiting forever. `fatal` stops the account's poller;
    `failed` keeps the existing bounded retry.
    """
    try:
        value = int(code)
    except (TypeError, ValueError):
        return "failed"
    if value == 0:
        return "ok"
    if value == -14:
        return "fatal"
    text = errmsg.strip().lower() if isinstance(errmsg, str) else ""
    if value == -2 and text != "invalid arguments":
        return "blocked"
    return "failed"


def finish(row, ok, now):
    row.lease = None
    row.status = "sent" if ok else ("failed" if row.attempts >= OUTBOX_ATTEMPTS else "pending")
    row.available = now + retry_delay(row.attempts) if row.status == "pending" else 0


def _error_code(code):
    try:
        return int(code)
    except (TypeError, ValueError):
        return None


def ack(db, account, outbox_id, lease, ok, provider_message_id=None,
        error_code=None, error_msg=None):
    row = db.scalar(select(Outbox).filter_by(account=account.account, outbox_id=outbox_id))
    if not row or row.status != "leased" or not secrets.compare_digest(row.lease or "", lease):
        raise ChannelError(409, "Stale lease")
    pid = str(provider_message_id).strip() if provider_message_id is not None else ""
    if ok and pid:
        row.provider_message_id = pid
    now = int(time.time())
    now_ms = get_unix_timestamp()
    if ok:
        finish(row, True, now)
        row.error_code = None
        row.last_error = None
        context = context_for(db, account, row.peer)
        if context is not None:
            context.sent_count = next_sent_count(context.sent_count)
        _clear_send_error(db, account, row.peer)
        if row.delivery_id:
            _sync_delivery_ids(db, {row.delivery_id}, now_ms)
        return {"ok": True}
    code = _error_code(error_code)
    row.error_code = code
    if send_outcome(error_code, error_msg) == "blocked":
        row.lease = None
        row.status = "blocked_on_context"
        row.attempts = 0
        row.available = 0
        # The provider says only `ret=-2`; our own accounting says which limit.
        context = context_for(db, account, row.peer)
        state = context_window(context, now_ms)
        row.last_error = window_reason(state) if state != "fresh" else "send_blocked:context"
        if context is not None and state == "fresh":
            # A rejection we cannot explain from our own count still means the
            # token is unusable: saturate it so the rest of the backlog parks
            # without spending one rejected provider call per row.
            context.sent_count = WINDOW_SENDS
        _note(db, account, row.peer, row.last_error, now)
        if row.delivery_id:
            _sync_delivery_ids(db, {row.delivery_id}, now_ms)
        return {"ok": True}
    finish(row, False, now)
    if row.status == "failed":
        row.last_error = "send_attempts_exhausted"
    elif code is not None:
        row.last_error = f"send_failed:{code}"
    else:
        row.last_error = "send_rejected"
    _note(db, account, row.peer, row.last_error, now)
    if row.delivery_id:
        _sync_delivery_ids(db, {row.delivery_id}, now_ms)
    return {"ok": True}
