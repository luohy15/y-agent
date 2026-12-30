import asyncio
import os
import re
from typing import List, Optional

import jwt
from loguru import logger
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from storage.repository.user import get_user_by_telegram_id, bind_telegram_id, unbind_telegram_id
from storage.repository.chat import find_latest_chat_by_role
from storage.service import entry_chat, notice_text
from storage.service import user_preference as user_pref_service
from storage.service.inbound_quote import QuoteContext, format_quoted_message
from storage.service.inbound_route import (
    resolve_todo_route, usage_notice, validate_tag_route,
)
from storage.service.reply_route import split_inbound_route
from storage.service.checkin_inbound import handle_checkin_inbound, is_checkin_command
from storage.service.telegram import resolve_target
from storage.entity.dto import Message
from storage.util import generate_id, generate_message_id, get_utc_iso8601_timestamp, get_unix_timestamp, get_telegram_bot_token, send_telegram_message
# generate_id remains for non-chat identifiers (e.g. safe_file_id fallback).
from api.util.attachments import classify_document, save_attachment_bytes, MAX_ATTACHMENT_BYTES
from api.util.gateway_voice import VoiceRejected, process_inbound_voice, voice_notice
from api.util.images import resolve_message_image_paths, save_image_bytes
from api.util.telegram_album import enqueue_album_update, wait_for_album_update

router = APIRouter(prefix="/telegram")

_ACCESS_REFUSAL = "This account is not approved."


def _account_admitted(user_id, email) -> bool:
    from storage.service.user_access import request_admitted

    try:
        return bool(request_admitted(user_id, email).get("admitted"))
    except Exception:
        logger.exception("telegram admission check failed")
        return False


async def _refuse_unapproved(telegram_chat_id, user) -> bool:
    if _account_admitted(user.id, getattr(user, "email", None)):
        return False
    await _send_protocol_message(telegram_chat_id, _ACCESS_REFUSAL)
    return True


async def _send_protocol_message(chat_id, text: str):
    """Channel-protocol reply for unbound/unapproved/binding traffic (no entry)."""
    await asyncio.to_thread(send_telegram_message, TELEGRAM_BOT_TOKEN, chat_id, text)


def _record_telegram_inbound(
    user, message: dict, content: str, *,
    images=None, files=None, voice=None, reply_route=None,
):
    if user is None:
        return
    if not _account_admitted(user.id, getattr(user, "email", None)):
        return
    message_id = message.get("message_id")
    entry_chat.record_inbound_sync(
        user.id,
        content=content or "",
        source="gateway",
        external_id=f"telegram:{message_id}" if message_id is not None else None,
        images=images,
        files=files,
        voice=voice,
        reply_route=reply_route,
        delivery=entry_chat.delivery_payload("received"),
    )

def _reply_target_sender(reply: dict) -> Optional[str]:
    sender = reply.get("from")
    if not isinstance(sender, dict):
        return None
    return "assistant" if sender.get("is_bot") else "you"


def _reply_target_media(reply: dict) -> tuple[Optional[str], Optional[str]]:
    """`(media_kind, media_name)` for a reply target, used when it has no text."""
    if reply.get("photo") is not None:
        return "image", None
    document = reply.get("document")
    if isinstance(document, dict):
        name = document.get("file_name")
        return "file", name if isinstance(name, str) and name else None
    if reply.get("voice") is not None or reply.get("audio") is not None:
        return "voice", None
    if reply.get("video") is not None or reply.get("video_note") is not None:
        return "video", None
    if reply.get("animation") is not None or reply.get("sticker") is not None:
        return "attachment", None
    return None, None


def _reply_context(message: dict) -> Optional[QuoteContext]:
    """Quote context from an inbound Telegram message, or None.

    Precedence is the explicitly selected quote (`message.quote.text`), then the
    direct reply target's `text`, then that target's `caption`. Only the direct
    `reply_to_message` is read: nested replies, `external_reply`, and
    `reply_to_story` are ignored. Sender attribution comes from that reply
    target even for a selected quote. A reply target with no text or caption
    keeps its media placeholder (`[image]`, `[file: <name>]`, `[voice]`,
    `[video]`, `[attachment]`) so a quote is never silently dropped.
    """
    reply = message.get("reply_to_message")
    reply = reply if isinstance(reply, dict) else None
    sender = _reply_target_sender(reply) if reply is not None else None
    quote = message.get("quote")
    if isinstance(quote, dict):
        text = (quote.get("text") or "").strip()
        if text:
            return QuoteContext(text=text, sender=sender)
    if reply is not None:
        text = (reply.get("text") or "").strip()
        if not text:
            text = (reply.get("caption") or "").strip()
        media_kind, media_name = _reply_target_media(reply)
        if text or media_kind:
            return QuoteContext(
                text=text, sender=sender, media_kind=media_kind, media_name=media_name,
            )
    return None


def _with_reply_context(body: str, context: Optional[QuoteContext]) -> str:
    """Prepend `context` as a shared Markdown blockquote, or return `body`."""
    return format_quoted_message(body, context)


TELEGRAM_BOT_TOKEN = get_telegram_bot_token()
TELEGRAM_WEBHOOK_SECRET = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")
JWT_SECRET_KEY = os.environ.get("JWT_SECRET_KEY")
JWT_ALGORITHM = "HS256"


def _bot_api_url(method: str) -> str:
    return f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/{method}"


async def _send_message(chat_id, text: str, *, user_id: Optional[int] = None, source: str = "system"):
    """Send a user-visible channel reply through the single gateway exit."""
    if user_id is None:
        try:
            user = await asyncio.to_thread(get_user_by_telegram_id, chat_id)
            user_id = user.id if user else None
        except Exception:
            user_id = None
    if not user_id:
        await _send_protocol_message(chat_id, text)
        return
    from storage.service import gateway as gateway_service

    result = await asyncio.to_thread(
        gateway_service.send, user_id, text,
        message_type=source, channel="telegram",
    )
    if not result.ok:
        logger.warning("telegram route notice gateway send failed user_id={} error={}", user_id, result.error)



class TelegramImageUpload(BaseModel):
    filename: str
    content_base64: str


class SendMessageRequest(BaseModel):
    text: str = ""
    images: Optional[List[str]] = None
    image_uploads: Optional[List[TelegramImageUpload]] = None


@router.post("/send")
async def telegram_send(req: SendMessageRequest, request: Request):
    """Send a Telegram message or images through the gateway Telegram channel.

    Body:
      text: message body (markdown ok; server converts to Telegram HTML)
    """
    user_id = request.state.user_id
    text = req.text.strip() if req.text else ""
    images = req.images or []
    image_uploads = req.image_uploads or []
    if not text and not images and not image_uploads:
        raise HTTPException(status_code=400, detail="text or images is required")

    target = resolve_target(user_id)
    if not target:
        raise HTTPException(
            status_code=404,
            detail="No Telegram DM target. /bind your account in Telegram first.",
        )

    resolved_images = resolve_message_image_paths(
        images, image_uploads, prefix="telegram-upload",
    )
    from storage.service import gateway as gateway_service
    result = await asyncio.to_thread(
        gateway_service.send,
        user_id,
        text,
        message_type="manual",
        channel="telegram",
        images=resolved_images,
    )
    if not result.ok:
        if result.error in ("telegram_unavailable", "no_channel"):
            raise HTTPException(
                status_code=404,
                detail="No Telegram DM target. /bind your account in Telegram first.",
            )
        if resolved_images:
            raise HTTPException(status_code=502, detail="failed to deliver telegram photo")
        raise HTTPException(status_code=503, detail=result.to_dict())
    return {"ok": True}


def _telegram_inbound_content(message: dict, user) -> str:
    text = (message.get("text") or "").strip()
    if text:
        return text
    caption = (message.get("caption") or "").strip()
    if caption:
        return caption
    language = user_pref_service.get_language(user.id)
    if message.get("photo"):
        return notice_text.notice("media_image", language)
    if isinstance(message.get("document"), dict):
        return notice_text.notice("media_file", language)
    if isinstance(message.get("voice"), dict):
        return "[voice]"
    if isinstance(message.get("audio"), dict):
        return "[audio]"
    return "[attachment]"


_album_tasks: set[asyncio.Task] = set()


def _schedule_album_batch(message: dict) -> None:
    task = asyncio.create_task(_run_album_batch(message))
    _album_tasks.add(task)
    task.add_done_callback(_album_tasks.discard)


async def _run_album_batch(message: dict) -> None:
    try:
        album_messages = await wait_for_album_update(message)
        if album_messages:
            await _process_message(album_messages[0], album_messages=album_messages)
    except Exception:
        logger.exception("telegram album processing failed")


@router.post("/webhook")
async def telegram_webhook(request: Request):
    """Handle incoming Telegram updates."""
    # Verify the secret token set via setWebhook(secret_token=...)
    if not TELEGRAM_WEBHOOK_SECRET:
        logger.error("telegram webhook: TELEGRAM_WEBHOOK_SECRET not configured")
        return {"ok": False}
    token = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if token != TELEGRAM_WEBHOOK_SECRET:
        logger.warning("telegram webhook: invalid secret token")
        return {"ok": False}

    body = await request.json()
    logger.info("telegram webhook update_id={} keys={}", body.get("update_id"), sorted(body.keys()))
    message = body.get("message")
    if not message:
        logger.info("telegram webhook: no message in body")
        return {"ok": True}

    # The Telegram group is retired: only private chats are eligible. Ignore
    # everything else before any photo download, command, or chat write, and
    # don't post a rejection back into the (retired) group.
    chat_type = message.get("chat", {}).get("type")
    if chat_type != "private":
        logger.info("telegram webhook: ignoring non-private chat type={}", chat_type)
        return {"ok": True}

    # A Telegram photo album arrives as one update per photo sharing a
    # media_group_id. Spool the update and acknowledge the webhook immediately;
    # waiting for the quiet window in the response would serialize Telegram's
    # next album update and split the group. One background task becomes the
    # finalizer and merges the group before download, record, and route.
    if message.get("photo") and message.get("media_group_id"):
        if enqueue_album_update(message):
            _schedule_album_batch(message)
        return {"ok": True}
    return await _process_message(message)


async def _process_message(message: dict, *, album_messages=None):
    # Direct reply / selected quote only. Commands, route prefixes, and the
    # empty-text return below stay on the raw typed text; composition happens
    # at the three delivery hand-offs.
    reply_context = _reply_context(message)
    if album_messages:
        for item in album_messages[1:]:
            if reply_context is None:
                reply_context = _reply_context(item)

    telegram_chat_id = message["chat"]["id"]
    telegram_user_id = message["from"]["id"]
    text = message.get("text", "").strip()

    # Handle photo messages
    images = []
    files: List[str] = []
    if message.get("photo"):
        user = get_user_by_telegram_id(telegram_user_id)
        if not user:
            await _send_protocol_message(telegram_chat_id, "Please /bind your account first.")
            return {"ok": True}
        if await _refuse_unapproved(telegram_chat_id, user):
            return {"ok": True}
        from agent.config import resolve_vm_config
        vm_config = resolve_vm_config(user.id)
        if album_messages:
            captions = [
                (item.get("caption") or "").strip()
                for item in album_messages
                if (item.get("caption") or "").strip()
            ]
            text = "\n".join(captions) or notice_text.notice(
                "media_image", user_pref_service.get_language(user.id))
            for item in album_messages:
                images.extend(
                    await _download_telegram_photos(item["photo"], vm_config=vm_config)
                )
        else:
            text = message.get("caption", "").strip() or notice_text.notice(
                "media_image", user_pref_service.get_language(user.id))
            images = await _download_telegram_photos(message["photo"], vm_config=vm_config)

    # A private-chat document is one file; photo albums are merged upstream.
    # Photos stay on the image path; a document is never sent as an image block.
    document = message.get("document") if not message.get("photo") else None
    if isinstance(document, dict):
        user = get_user_by_telegram_id(telegram_user_id)
        if not user:
            await _send_protocol_message(telegram_chat_id, "Please /bind your account first.")
            return {"ok": True}
        if await _refuse_unapproved(telegram_chat_id, user):
            return {"ok": True}
        text = (message.get("caption") or "").strip() or notice_text.notice(
            "media_file", user_pref_service.get_language(user.id))
        kind = classify_document(document)
        if kind:
            _record_telegram_inbound(user, message, text)
            await _send_message(telegram_chat_id, _document_reply(kind))
            return {"ok": True}
        action, block = await _document_node_block(user, text)
        if action == "reply":
            _record_telegram_inbound(user, message, text)
            await _send_message(telegram_chat_id, block or _document_reply("download_failed"))
            return {"ok": True}
        if action == "store":
            from agent.config import resolve_vm_config
            saved, kind = await _download_telegram_document(
                document, vm_config=resolve_vm_config(user.id),
            )
            if kind or not saved:
                _record_telegram_inbound(user, message, text)
                await _send_message(telegram_chat_id, _document_reply(kind or "download_failed"))
                return {"ok": True}
            files = [saved]

    # A music/audio upload has no voice path: reject it explicitly instead of
    # dropping the update, and never open an empty turn for it.
    if isinstance(message.get("audio"), dict):
        user = get_user_by_telegram_id(telegram_user_id)
        if not user:
            await _send_protocol_message(telegram_chat_id, "Please /bind your account first.")
            return {"ok": True}
        if await _refuse_unapproved(telegram_chat_id, user):
            return {"ok": True}
        _record_telegram_inbound(
            user, message, _telegram_inbound_content(message, user),
        )
        await _send_message(telegram_chat_id, voice_notice("unsupported_type", "telegram"))
        return {"ok": True}

    # A voice note is transcribed through the shared gateway voice service.
    # The target route is resolved before the download, then the transcript
    # becomes the body delivered to that chat.
    voice = message.get("voice")
    if isinstance(voice, dict):
        user = get_user_by_telegram_id(telegram_user_id)
        if not user:
            await _send_protocol_message(telegram_chat_id, "Please /bind your account first.")
            return {"ok": True}
        if await _refuse_unapproved(telegram_chat_id, user):
            return {"ok": True}
        language = user_pref_service.get_language(user.id)
        caption = (message.get("caption") or "").strip()
        route = split_inbound_route(caption)
        route_body = route.body if route.kind else caption
        target_chat = None
        notice = None
        reply_route = None
        normalized_tag = None
        if route.kind == "chat":
            reply_route = {"kind": "chat", "chat_id": route.ref}
            from storage.repository import chat as chat_repo
            target_chat = await chat_repo.get_chat(user.id, route.ref)
            if not target_chat:
                notice = notice_text.notice(
                    "route_chat_not_found", language, chat_id=route.ref)
        elif route.kind == "todo":
            reply_route = {"kind": "todo", "todo_id": route.ref}
            target_chat, notice = await resolve_todo_route(user.id, route.ref)
        elif route.kind == "tag":
            normalized_tag, tag_notice = validate_tag_route(user.id, route.ref)
            if normalized_tag:
                reply_route = {"kind": "manager", "manager_identity": normalized_tag}
            if tag_notice:
                notice = tag_notice
        else:
            target_chat = find_latest_chat_by_role(user.id, "manager")
        if notice:
            _record_telegram_inbound(
                user, message,
                caption or _telegram_inbound_content(message, user),
                reply_route=reply_route,
            )
            await _send_message(telegram_chat_id, notice)
            return {"ok": True}
        voice_chat = target_chat if target_chat is not None else find_latest_chat_by_role(user.id, "manager")
        try:
            voice_result = await process_inbound_voice(
                user_id=user.id, chat=voice_chat, fetch=_voice_fetcher(voice),
                duration_ms=_voice_duration_ms(voice), label="telegram", channel="telegram",
            )
        except VoiceRejected as exc:
            _record_telegram_inbound(
                user, message,
                caption or _telegram_inbound_content(message, user),
                reply_route=reply_route,
            )
            await _send_message(telegram_chat_id, voice_notice(exc.code, "telegram"))
            return {"ok": True}
        except Exception as exc:
            # diagnose=True would dump the message/voice locals; log only the
            # exception type so no caption, file id or token reaches the log.
            logger.error("telegram voice failed: {}", type(exc).__name__)
            _record_telegram_inbound(
                user, message,
                caption or _telegram_inbound_content(message, user),
                reply_route=reply_route,
            )
            await _send_message(telegram_chat_id, voice_notice("unavailable", "telegram"))
            return {"ok": True}
        message_voice = voice_result.as_message_voice()
        body = voice_result.text
        if route_body.strip():
            body = f"{route_body}\n\n{voice_result.text}"
        if route.kind is None and not caption.strip():
            parsed = split_inbound_route(body)
            if parsed.kind:
                route = parsed
                route_body = parsed.body
                body = route_body
                target_chat = None
                notice = None
                reply_route = None
                normalized_tag = None
                if route.kind == "chat":
                    reply_route = {"kind": "chat", "chat_id": route.ref}
                    from storage.repository import chat as chat_repo
                    target_chat = await chat_repo.get_chat(user.id, route.ref)
                    if not target_chat:
                        notice = notice_text.notice(
                            "route_chat_not_found", language, chat_id=route.ref)
                elif route.kind == "todo":
                    reply_route = {"kind": "todo", "todo_id": route.ref}
                    if not route_body.strip():
                        notice = usage_notice(route.ref)
                    else:
                        target_chat, notice = await resolve_todo_route(user.id, route.ref)
                else:
                    normalized_tag, tag_notice = validate_tag_route(user.id, route.ref)
                    if normalized_tag:
                        reply_route = {"kind": "manager", "manager_identity": normalized_tag}
                    if tag_notice:
                        notice = tag_notice
        if route.kind == "tag" and notice is None and target_chat is None:
            if not body.strip():
                notice = notice_text.notice("tag_usage", language, tag=normalized_tag)
            elif normalized_tag:
                from storage.service import chat as chat_service
                target_chat = await chat_service.ensure_manager_session(user.id, normalized_tag)
        if route.kind in ("chat", "todo") and notice is None and not body.strip():
            notice = usage_notice(route.ref) if route.kind == "todo" else f"Usage: /{route.ref} <message>"
        if notice:
            _record_telegram_inbound(
                user, message,
                caption or voice_result.text,
                voice=message_voice, reply_route=reply_route,
            )
            await _send_message(telegram_chat_id, notice)
            return {"ok": True}
        _record_telegram_inbound(
            user, message,
            caption if caption.strip() else voice_result.text,
            voice=message_voice, reply_route=reply_route,
        )
        body = _with_reply_context(body, reply_context)
        if route.kind in ("chat", "todo", "tag"):
            return await _handle_routed_message(
                telegram_chat_id, telegram_user_id, target_chat.id, body,
                voice=message_voice,
            )
        return await _handle_message(
            telegram_chat_id, telegram_user_id, body, voice=message_voice,
        )

    if not text:
        logger.info("telegram webhook: empty text")
        return {"ok": True}

    command_user = get_user_by_telegram_id(telegram_user_id)
    command_approved = bool(
        command_user is not None
        and _account_admitted(command_user.id, getattr(command_user, "email", None))
    )
    # Handle /checkin command before any chat/route/quote handling
    if is_checkin_command(text):
        if command_approved:
            _record_telegram_inbound(command_user, message, text)
        return await _handle_checkin(telegram_chat_id, telegram_user_id, text)

    # Handle /bind command (the JWT is never recorded, only the command name)
    if text.startswith("/bind"):
        if command_approved:
            _record_telegram_inbound(command_user, message, "/bind")
        return await _handle_bind(telegram_chat_id, telegram_user_id, text)

    # Handle /unbind command
    if text == "/unbind":
        if command_approved:
            _record_telegram_inbound(command_user, message, "/unbind")
        return await _handle_unbind(telegram_chat_id, telegram_user_id)

    # Handle /clear command — start a new session
    if text == "/clear":
        if command_approved:
            _record_telegram_inbound(command_user, message, "/clear")
        return await _handle_clear(telegram_chat_id, telegram_user_id)

    # Handle /start command
    if text == "/start":
        user = get_user_by_telegram_id(telegram_user_id)
        if user is not None and _account_admitted(user.id, getattr(user, "email", None)):
            _record_telegram_inbound(user, message, text)
        await _send_protocol_message(
            telegram_chat_id,
            "Welcome to y-agent bot!\n\n"
            "Use /bind <jwt_token> to link your account.\n"
            "Use /unbind to unlink your account.\n"
            "Use /clear to start a new session.\n"
            "Send any text to chat.\n"
            "Prefix with /<chat_id> to target a specific chat (e.g. /ba4988 hi).\n"
            "Prefix with /<todo_id> to target the leader chat of a todo (e.g. /1938 hi).",
        )
        return {"ok": True}

    user = get_user_by_telegram_id(telegram_user_id)
    if not user:
        await _send_protocol_message(telegram_chat_id, "Please /bind your account first.")
        return {"ok": True}
    if await _refuse_unapproved(telegram_chat_id, user):
        return {"ok": True}

    # Explicit chat, todo or tag routing: `/<chat_id> <message>`,
    # `/<todo_id> <message>` or `/<tag> <message>` targets a specific chat
    # instead of the default role. The shared parser matches numeric chat
    # routes first, then todo routes, then tag candidates.
    route = split_inbound_route(text)
    if route.kind == "chat":
        reply_route = {"kind": "chat", "chat_id": route.ref}
        _record_telegram_inbound(
            user, message, text, images=images or None, files=files or None,
            reply_route=reply_route,
        )
        body = _with_reply_context(route.body, reply_context)
        return await _handle_routed_message(
            telegram_chat_id, telegram_user_id, route.ref, body,
            images=images, files=files,
        )

    if route.kind == "todo":
        reply_route = {"kind": "todo", "todo_id": route.ref}
        _record_telegram_inbound(
            user, message, text, images=images or None, files=files or None,
            reply_route=reply_route,
        )
        if not route.body.strip():
            await _send_message(telegram_chat_id, usage_notice(route.ref))
            return {"ok": True}
        body = _with_reply_context(route.body, reply_context)
        target_chat, notice = await resolve_todo_route(user.id, route.ref)
        if target_chat is None:
            await _send_message(telegram_chat_id, notice)
            return {"ok": True}
        return await _handle_routed_message(
            telegram_chat_id, telegram_user_id, target_chat.id, body,
            images=images, files=files,
        )

    if route.kind == "tag":
        language = user_pref_service.get_language(user.id)
        normalized_tag, tag_notice = validate_tag_route(user.id, route.ref)
        reply_route = (
            {"kind": "manager", "manager_identity": normalized_tag}
            if normalized_tag else None
        )
        _record_telegram_inbound(
            user, message, text, images=images or None, files=files or None,
            reply_route=reply_route,
        )
        if tag_notice:
            await _send_message(telegram_chat_id, tag_notice)
            return {"ok": True}
        if not route.body.strip():
            await _send_message(
                telegram_chat_id,
                notice_text.notice("tag_usage", language, tag=normalized_tag),
            )
            return {"ok": True}
        from storage.service import chat as chat_service
        target_chat = await chat_service.ensure_manager_session(user.id, normalized_tag)
        body = _with_reply_context(route.body, reply_context)
        return await _handle_routed_message(
            telegram_chat_id, telegram_user_id, target_chat.id, body,
            images=images, files=files,
        )

    # Regular message — route to chat
    _record_telegram_inbound(
        user, message, text, images=images or None, files=files or None,
    )
    return await _handle_message(
        telegram_chat_id, telegram_user_id, _with_reply_context(text, reply_context),
        images=images, files=files,
    )

def _document_reply(kind: str) -> str:
    if kind == "too_large":
        return "That file is larger than 20 MB, so it was not saved."
    return "Could not download that file from Telegram. Nothing was saved."


def _files_node_block_message(user_id: int, execution_target) -> Optional[str]:
    """Clear reply when this node cannot read an EC2 asset path, else None."""
    from agent.chat_target import ChatTargetUnavailable, UnknownChatTarget, layout

    try:
        node = layout(user_id, execution_target, use_cache=False)
    except (UnknownChatTarget, ChatTargetUnavailable) as exc:
        return f"File attachments are not supported: {exc}"
    if not node.supports_images:
        return (
            f"File attachments are not supported on node '{node.name}'. "
            "That node cannot read the stored file."
        )
    return None


async def _document_node_block(user, text: str) -> tuple[str, Optional[str]]:
    """Decide whether a document may be stored before the webhook routes it.

    Returns `("store", None)`, `("skip", None)`, or `("reply", message)`.
    Skip covers commands, an empty route body, and a route whose chat does not
    exist: nothing is stored, and the normal command or not-found reply still
    runs. A brand-new manager chat stores, because it runs on the default node.
    """
    if text.startswith("/bind") or text in {"/unbind", "/clear", "/start"} or is_checkin_command(text):
        return "skip", None
    route = split_inbound_route(text)
    target = None
    if route.kind == "chat":
        if not route.body.strip():
            return "skip", None
        from storage.repository import chat as chat_repo
        target = await chat_repo.get_chat(user.id, route.ref)
        if not target:
            return "skip", None
    elif route.kind == "todo":
        if not route.body.strip():
            return "skip", None
        target, _notice = await resolve_todo_route(user.id, route.ref)
        if not target:
            return "skip", None
    elif route.kind == "tag":
        if not route.body.strip():
            return "skip", None
        normalized, tag_notice = validate_tag_route(user.id, route.ref)
        if tag_notice or not normalized:
            return "skip", None
        from storage.service import chat as chat_service
        target = await chat_service.ensure_manager_session(user.id, normalized)
    else:
        target = find_latest_chat_by_role(user.id, "manager")
        if not target:
            return "store", None
    block = _files_node_block_message(user.id, target.execution_target)
    if block:
        return "reply", block
    return "store", None


async def _download_telegram_document(document: dict, *, vm_config=None):
    """Download one document. Returns (path, None) or (None, error code)."""
    file_id = document.get("file_id")
    filename = document.get("file_name") or "file"
    if not file_id or not TELEGRAM_BOT_TOKEN:
        return None, "download_failed"
    import httpx

    try:
        async with httpx.AsyncClient() as client:
            resp = await client.get(_bot_api_url("getFile"), params={"file_id": file_id})
            if not resp.is_success:
                logger.error("telegram document getFile failed: {}", resp.text)
                return None, "download_failed"
            file_path = resp.json()["result"]["file_path"]
            file_url = f"https://api.telegram.org/file/bot{TELEGRAM_BOT_TOKEN}/{file_path}"
            resp = await client.get(file_url)
            if not resp.is_success:
                logger.error("telegram document download failed: {}", resp.status_code)
                return None, "download_failed"
            if len(resp.content) > MAX_ATTACHMENT_BYTES:
                return None, "too_large"
            saved = save_attachment_bytes(
                resp.content, filename, prefix="telegram", vm_config=vm_config,
            )
            return saved, None
    except Exception as exc:
        logger.error("telegram document download error: {}", type(exc).__name__)
        return None, "download_failed"


def _voice_duration_ms(voice: dict):
    """Declared Telegram duration in seconds as milliseconds, or None."""
    duration = voice.get("duration")
    if isinstance(duration, bool) or not isinstance(duration, (int, float)) or duration <= 0:
        return None
    return int(duration * 1000)


def _voice_fetcher(voice: dict):
    """Thin streamed getFile downloader for one Telegram voice note."""

    async def fetch(max_bytes):
        file_id = voice.get("file_id")
        if not file_id or not TELEGRAM_BOT_TOKEN:
            raise VoiceRejected("download_failed")
        # getFile is a round-trip of its own; reject a declared oversize note
        # before it when Telegram already told us the byte count.
        declared = voice.get("file_size")
        if type(declared) is int and declared > max_bytes:
            raise VoiceRejected("too_large")
        import httpx

        try:
            async with httpx.AsyncClient(
                follow_redirects=False, timeout=httpx.Timeout(20, connect=15),
            ) as client:
                resp = await client.get(_bot_api_url("getFile"), params={"file_id": file_id})
                if not resp.is_success:
                    logger.error("telegram voice getFile failed: {}", resp.status_code)
                    raise VoiceRejected("download_failed")
                file_path = resp.json()["result"]["file_path"]
                file_url = f"https://api.telegram.org/file/bot{TELEGRAM_BOT_TOKEN}/{file_path}"
                async with client.stream("GET", file_url) as response:
                    if response.status_code != 200:
                        raise VoiceRejected("download_failed")
                    length = response.headers.get("content-length", "")
                    if length.isdigit() and int(length) > max_bytes:
                        raise VoiceRejected("too_large")
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > max_bytes:
                            raise VoiceRejected("too_large")
                    if not data:
                        raise VoiceRejected("download_failed")
                    return bytes(data)
        except VoiceRejected:
            raise
        except Exception as exc:
            # The frame holds file_url, which contains the bot token; loguru's
            # diagnose=True would print it, so log only the exception type.
            logger.error("telegram voice download failed: {}", type(exc).__name__)
            raise VoiceRejected("download_failed") from None

    return fetch


async def _download_telegram_photos(photo_sizes: list, *, vm_config=None) -> List[str]:
    """Download the largest photo from Telegram and return stored image paths."""
    if not photo_sizes or not TELEGRAM_BOT_TOKEN:
        return []

    # Telegram sends multiple sizes; last is largest
    file_id = photo_sizes[-1]["file_id"]
    import httpx

    try:
        async with httpx.AsyncClient() as client:
            # Get file path
            resp = await client.get(_bot_api_url("getFile"), params={"file_id": file_id})
            if not resp.is_success:
                logger.error("telegram getFile failed: {}", resp.text)
                return []
            file_path = resp.json()["result"]["file_path"]

            # Download file
            file_url = f"https://api.telegram.org/file/bot{TELEGRAM_BOT_TOKEN}/{file_path}"
            resp = await client.get(file_url)
            if not resp.is_success:
                logger.error("telegram file download failed: {}", resp.status_code)
                return []

            ext = file_path.rsplit(".", 1)[-1] if "." in file_path else "jpg"
            saved_path = _save_telegram_image(resp.content, ext, file_id, vm_config=vm_config)
            return [str(saved_path)]
    except Exception as exc:
        logger.error("telegram photo download error: {}", type(exc).__name__)
        return []


def _save_telegram_image(content: bytes, ext: str, file_id: str, *, vm_config=None) -> str:
    safe_ext = re.sub(r"[^a-zA-Z0-9]", "", ext.lower()) or "jpg"
    safe_file_id = re.sub(r"[^a-zA-Z0-9_-]", "", file_id)[-12:] or generate_id()
    return save_image_bytes(content, prefix=f"telegram-{safe_file_id}", suffix=safe_ext, vm_config=vm_config)



async def _handle_checkin(telegram_chat_id, telegram_user_id, text: str):
    user = get_user_by_telegram_id(telegram_user_id)
    if not user:
        await _send_protocol_message(telegram_chat_id, "Please /bind your account first.")
        return {"ok": True}
    if await _refuse_unapproved(telegram_chat_id, user):
        return {"ok": True}
    reply = await handle_checkin_inbound(user.id, text)
    await _send_message(telegram_chat_id, reply)
    return {"ok": True}


async def _handle_bind(telegram_chat_id, telegram_user_id, text: str):
    parts = text.split(maxsplit=1)
    if len(parts) < 2:
        await _send_protocol_message(telegram_chat_id, "Usage: /bind <jwt_token>\n\nGet your token from the web app or CLI (y login).")
        return {"ok": True}

    token = parts[1].strip()
    try:
        payload = jwt.decode(token, JWT_SECRET_KEY, algorithms=[JWT_ALGORITHM])
    except (jwt.ExpiredSignatureError, jwt.InvalidTokenError):
        await _send_protocol_message(telegram_chat_id, "Invalid or expired token. Please get a fresh token from the web app or CLI.")
        return {"ok": True}

    email = payload.get("email", "")
    if not _account_admitted(payload.get("user_id"), email):
        await _send_protocol_message(telegram_chat_id, _ACCESS_REFUSAL)
        return {"ok": True}

    user = bind_telegram_id(email, telegram_user_id)
    if user:
        await _send_protocol_message(telegram_chat_id, f"Bound to account: {email}")
    else:
        await _send_protocol_message(telegram_chat_id, f"No account found for: {email}")
    return {"ok": True}


async def _handle_unbind(telegram_chat_id, telegram_user_id):
    user = unbind_telegram_id(telegram_user_id)
    if user:
        await _send_protocol_message(telegram_chat_id, f"Unbound account: {user.email}")
    else:
        await _send_protocol_message(telegram_chat_id, "No account is bound to this Telegram user.")
    return {"ok": True}


async def _handle_clear(telegram_chat_id, telegram_user_id):
    """Start a new session. The Telegram group is retired, so /clear always
    restarts the manager session — there is no per-role forum branch left."""
    user = get_user_by_telegram_id(telegram_user_id)
    if not user:
        await _send_protocol_message(telegram_chat_id, "Please /bind your account first.")
        return {"ok": True}
    if await _refuse_unapproved(telegram_chat_id, user):
        return {"ok": True}

    from storage.service import chat as chat_service
    await chat_service.restart_manager_session(user.id)
    await _send_message(telegram_chat_id, "New session started.")
    return {"ok": True}


async def _handle_routed_message(telegram_chat_id, telegram_user_id, target_chat_id: str, text: str, images: Optional[List[str]] = None, files: Optional[List[str]] = None, voice: Optional[dict] = None):
    r"""Route a Telegram message to an explicit chat by id.

    Triggered when the DM matches `/<6hex>` routing. Looks up the chat scoped
    to the bound user (so a stranger's chat id resolves as 'not found'), then
    delivers via `deliver_user_message` — same append-or-steer semantics as
    the dispatch-shaped `/api/chat/message` path. The target chat receives the
    message but does not reply to Telegram: only the manager DM emits
    replies, and child chats addressed by id stay silent.
    """
    user = get_user_by_telegram_id(telegram_user_id)
    if not user:
        await _send_protocol_message(telegram_chat_id, "Please /bind your account first.")
        return {"ok": True}
    if await _refuse_unapproved(telegram_chat_id, user):
        return {"ok": True}

    if not text.strip():
        await _send_message(telegram_chat_id, f"Usage: /{target_chat_id} <message>")
        return {"ok": True}

    from storage.repository import chat as chat_repo
    target_chat = await chat_repo.get_chat(user.id, target_chat_id)
    if not target_chat:
        await _send_message(telegram_chat_id, notice_text.notice(
            "route_chat_not_found", user_pref_service.get_language(user.id),
            chat_id=target_chat_id))
        return {"ok": True}

    if files:
        block = _files_node_block_message(user.id, target_chat.execution_target)
        if block:
            await _send_message(telegram_chat_id, block)
            return {"ok": True}

    from storage.service import chat as chat_service
    from storage.service import vm_config as vm_service
    try:
        await chat_service.deliver_user_message(
            user.id, target_chat, text,
            images=images, files=files, voice=voice, source="telegram", human_reply=True,
            trace_id=target_chat.trace_id, role=target_chat.role,
            skill=target_chat.skill,
            work_dir=target_chat.work_dir,
        )
    except chat_service.resume_gate.ChatReadOnly as exc:
        await _send_message(telegram_chat_id, f"{exc} Continue from the web, or use /clear then resend to start a new manager chat.")
    except vm_service.ChatDispatchDisabled as exc:
        await _send_message(telegram_chat_id, f"Chat messages cannot be delivered: {exc}. Start a new chat on the default node.")
    except Exception as e:
        logger.exception("_handle_routed_message: failed to deliver: {}", e)
    return {"ok": True}


async def _handle_message(telegram_chat_id, telegram_user_id, text: str, images: Optional[List[str]] = None, files: Optional[List[str]] = None, voice: Optional[dict] = None):
    logger.info("_handle_message: telegram_chat_id={} telegram_user_id={} text_len={} images={} files={}", telegram_chat_id, telegram_user_id, len(text or ""), len(images) if images else 0, len(files) if files else 0)
    user = get_user_by_telegram_id(telegram_user_id)
    if not user:
        logger.info("_handle_message: no user bound for telegram_user_id={}", telegram_user_id)
        await _send_protocol_message(telegram_chat_id, "Please /bind your account first.")
        return {"ok": True}

    logger.info("_handle_message: found user id={}", user.id)
    if await _refuse_unapproved(telegram_chat_id, user):
        return {"ok": True}

    # The Telegram group is retired: a DM always targets the manager role.
    role = 'manager'

    # Find or create chat for this role
    chat = find_latest_chat_by_role(user.id, role)
    logger.info("_handle_message: existing chat={}", chat.id if chat else None)

    if chat:
        # Append to an existing chat — deliver_user_message steers (append,
        # no enqueue) when the chat is already mid-turn, and enqueues when
        # idle, uniformly across every role including root ('manager'). Same
        # catch-all as _handle_routed_message: an uncaught failure here would
        # escape the webhook handler and make Telegram retry the update,
        # appending a duplicate user message on top of the one already saved.
        if files:
            block = _files_node_block_message(user.id, chat.execution_target)
            if block:
                await _send_message(telegram_chat_id, block)
                return {"ok": True}
        from storage.service import chat as chat_service
        from storage.service import vm_config as vm_service
        try:
            await chat_service.deliver_user_message(
                user.id, chat, text,
                images=images, files=files, voice=voice, source="telegram", human_reply=True,
                role=role, work_dir=chat.work_dir,
            )
        except chat_service.resume_gate.ChatReadOnly as exc:
            await _send_message(telegram_chat_id, f"{exc} Use /clear then resend, or continue from the web.")
        except vm_service.ChatDispatchDisabled as exc:
            await _send_message(telegram_chat_id, f"Chat messages cannot be delivered: {exc}. Use /clear to start a new manager chat on the default node.")
        except Exception as e:
            logger.exception("_handle_message: failed to deliver: {}", e)
        return {"ok": True}

    # Create new chat (allocate+insert with race retry)
    from storage.service import chat as chat_service
    from storage.dto.chat import Chat as ChatDTO
    from storage.repository import chat as chat_repo
    timestamp = get_utc_iso8601_timestamp()
    msg_dict = {
        "role": "user",
        "content": text,
        "timestamp": timestamp,
        "unix_timestamp": get_unix_timestamp(),
        "id": generate_message_id(),
        "source": "telegram",
    }
    if images:
        msg_dict["images"] = images
    if files:
        msg_dict["files"] = files
    if voice:
        msg_dict["voice"] = voice
    user_msg = Message.from_dict(msg_dict)

    def build(chat_id: str):
        chat = ChatDTO(
            id=chat_id,
            create_time=timestamp,
            update_time=timestamp,
            messages=[user_msg],
            role=role,
            manager_identity="general" if role == "manager" else None,
            running=True,
        )
        return chat

    chat = await chat_service.insert_generated_chat(user.id, build)
    chat_id = chat.id

    # Singleton root role: a Telegram DM creates a fresh root chat (no trace),
    # so release any prior holder of the same role. Normally a no-op because
    # this branch only runs when find_latest_chat_by_role returned None, but
    # the call hardens the invariant against future code changes.
    released = chat_repo.release_role(user.id, role, except_chat_id=chat_id, identity="general")
    if released:
        logger.info("Released role '{}' from {} previous chat(s) on Telegram new chat by user {}", role, released, user.id)

    # Queue for processing — pass role so runner knows where to route replies.
    # work_dir is forwarded so the worker resumes the existing claude-code
    # session under the same cwd it was created in (fresh chats from /clear
    # stay with work_dir=None, which lets the runner assign the default VM
    # cwd on first run).
    try:
        from storage.service.chat import send_chat_message
        send_chat_message(
            chat_id,
            user_id=user.id,
            role=role,
            work_dir=chat.work_dir,
        )
    except Exception as e:
        logger.exception("_handle_message: failed to queue message: {}", e)
    return {"ok": True}
