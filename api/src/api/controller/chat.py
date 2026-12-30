import asyncio
import gzip
import json
import os
import re
import time
from dataclasses import replace
from typing import Annotated, List, Literal, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator, model_validator
from storage.role import ENTRY_ROLE, effective_role, legacy_topic_to_role, validate_role
from storage.dto.chat import append_callback_marker, normalize_callback, validate_launch_env
from sse_starlette.sse import EventSourceResponse

from storage.service import bot_config as bot_service
from storage.service import chat as chat_service
from storage.service import chat_wakeup as wakeup_service
from storage.service import entry_chat as entry_chat_service
from storage.service import reference as reference_service
from storage.service import upload_job as uploads
from storage.service import user as users
from storage.service.chat import send_chat_message
from storage.service.chat_wakeup import ChatWakeupInvalid
from storage.util import generate_message_id, get_utc_iso8601_timestamp, get_unix_timestamp
from storage.entity.dto import Chat, Message
from storage.repository.chat import ChatIdCollision
from api.util.attachments import chat_attachment_dest, chat_attachment_path_from_upload
from api.util.chat_snapshot_cache import ChatSnapshotCache
from api.util.images import (
    chat_image_dest,
    chat_image_path_from_upload,
    resolve_message_image_paths,
    validate_chat_image_upload,
)
from api.util.tool_content import (
    TOOL_CONTENT_LIMIT_MAX,
    TOOL_CONTENT_LIMIT_MIN,
    apply_tool_content_limit,
    assistant_tool_call_arguments,
    drop_duplicate_tool_arguments,
    duplicate_tool_call_ids,
    truncate_tool_content,
)

router = APIRouter(prefix="/chat")


class ImageUpload(BaseModel):
    filename: str
    content_base64: str


class VoiceTakeRef(BaseModel):
    """One archived voice take a message carries (todo 4489).

    Shape-validated only: the `chat_voice_message` index is owner-scoped, so a
    forged or foreign id is inert, and the host never reads the module-owned
    take row. Legacy messages keep the single `{take_id, duration_ms}` shape.
    """

    take_id: str
    duration_ms: int

    @field_validator("take_id")
    @classmethod
    def check_take_id(cls, value):
        if not 1 <= len(value) <= 64:
            raise ValueError("take_id must be 1..64 characters")
        if "\0" in value:
            raise ValueError("take_id must not contain NUL")
        return value

    @field_validator("duration_ms")
    @classmethod
    def check_duration(cls, value):
        if not 0 <= value <= 120000:
            raise ValueError("duration_ms must be between 0 and 120000")
        return value


VoiceTakes = Annotated[List[VoiceTakeRef], Field(max_length=20)]

# A composer message carries at most ten staged files, each named by its
# canonical (36-character) upload id. The bytes already sit on the node.
MAX_ATTACHMENTS_PER_MESSAGE = 10
AttachmentUploadId = Annotated[str, Field(min_length=1, max_length=36)]
AttachmentUploadIds = Annotated[
    List[AttachmentUploadId], Field(max_length=MAX_ATTACHMENTS_PER_MESSAGE)
]
ImageUploadIds = AttachmentUploadIds


def _check_upload_id_total(image_upload_ids, attachment_upload_ids) -> None:
    total = len(image_upload_ids or []) + len(attachment_upload_ids or [])
    if total > MAX_ATTACHMENTS_PER_MESSAGE:
        raise ValueError(
            f"image_upload_ids and attachment_upload_ids together accept at most "
            f"{MAX_ATTACHMENTS_PER_MESSAGE} uploads"
        )


class CreateChatRequest(BaseModel):
    prompt: str
    images: Optional[List[str]] = None
    image_uploads: Optional[List[ImageUpload]] = None
    image_upload_ids: Optional[ImageUploadIds] = None
    attachment_upload_ids: Optional[AttachmentUploadIds] = None
    voice_takes: Optional[VoiceTakes] = None
    bot_name: Optional[str] = None
    bot_tier: Optional[str] = None
    backend: Optional[str] = None
    backend_version: Optional[str] = None
    provider_route: Optional[str] = None
    chat_id: Optional[str] = None
    vm_name: Optional[str] = None
    work_dir: Optional[str] = None
    post_hooks: Optional[list] = None
    reasoning_effort: Optional[str] = None
    execution_target: Optional[str] = None

    @model_validator(mode="after")
    def check_upload_id_total(self):
        _check_upload_id_total(self.image_upload_ids, self.attachment_upload_ids)
        return self


class CreateChatResponse(BaseModel):
    chat_id: str


class SendMessageRequest(BaseModel):
    prompt: str
    chat_id: Optional[str] = None
    images: Optional[List[str]] = None
    image_uploads: Optional[List[ImageUpload]] = None
    image_upload_ids: Optional[ImageUploadIds] = None
    attachment_upload_ids: Optional[AttachmentUploadIds] = None
    voice_takes: Optional[VoiceTakes] = None
    bot_name: Optional[str] = None
    bot_tier: Optional[str] = None
    backend: Optional[str] = None
    backend_version: Optional[str] = None
    provider_route: Optional[str] = None
    # vm_name / post_hooks are honored on the non-dispatch arm only (matching
    # the pre-unification /message route); the dispatch arm silently ignores
    # them, matching the pre-unification /notify route (which never accepted
    # them either).
    vm_name: Optional[str] = None
    work_dir: Optional[str] = None
    post_hooks: Optional[list] = None
    reasoning_effort: Optional[str] = None
    # Dispatch-shaped fields (cross-skill `y chat` targeting/trace). A request
    # carrying any of these is dispatch-shaped: see `_is_dispatch_shaped`.
    topic: Optional[str] = None  # deprecated input alias
    role: Optional[str] = None
    # Persistent Manager tag identity ('general' or a registered tag) (todo
    # 5051; `identity` is the legacy alias). Implies the manager role; without
    # force_new it delivers an internal message to that Manager's active session.
    tag: Optional[str] = None
    identity: Optional[str] = None
    skill: Optional[str] = None
    trace_id: Optional[str] = None
    from_topic: Optional[str] = None  # deprecated input alias
    from_role: Optional[str] = None
    from_chat_id: Optional[str] = None
    force_new: Optional[bool] = False
    fresh: Optional[bool] = False
    resume_work: Optional[bool] = None
    execution_target: Optional[str] = None
    launch_env: Optional[dict[str, str]] = None
    callback: Optional[dict[str, str]] = None

    @field_validator("launch_env")
    @classmethod
    def check_launch_env(cls, value):
        validate_launch_env(value)
        return value

    @field_validator("callback")
    @classmethod
    def check_callback(cls, value):
        return normalize_callback(value)


    @field_validator("role", "from_role")
    @classmethod
    def check_roles(cls, value):
        return validate_role(value)

    @model_validator(mode="after")
    def map_legacy_topics(self):
        if self.topic is not None:
            logger.warning("Deprecated chat topic input; use role or skill")
            if "role" not in self.model_fields_set:
                self.role = legacy_topic_to_role(self.topic)
                if self.role is None and not self.skill:
                    self.skill = self.topic or None
        if "from_role" not in self.model_fields_set:
            self.from_role = legacy_topic_to_role(self.from_topic)
        if self.fresh:
            logger.warning("Deprecated chat fresh input; use force_new")
            self.force_new = True
        return self

    @model_validator(mode="after")
    def check_upload_id_total(self):
        _check_upload_id_total(self.image_upload_ids, self.attachment_upload_ids)
        return self


class SendMessageResponse(BaseModel):
    ok: bool = True
    chat_id: str
    trace_id: Optional[str] = None
    handoff_state: Optional[str] = None
    handoff_warning: Optional[str] = None


class EnsureManagerRequest(BaseModel):
    tag: Optional[str] = None
    identity: Optional[str] = None


class StopChatRequest(BaseModel):
    chat_id: str
    vm_name: Optional[str] = None


# Inline backends have no detached tmux session to tear down.
_INLINE_STOP_BACKENDS = {"perplexity", "openai", "xai_web", "xai_x"}


def admit_execution_target(user_id: int, requested, existing_target, has_images: bool, *,
                           has_files: bool = False, existing: bool = False):
    """Accept a node name or reject it with 422.

    ``existing`` is separate from the stored value: an ordinary orchestrator
    chat stores NULL, and NULL resolves to ``default``. A create passes
    ``existing=False``. An existing chat rejects any explicit request that
    differs from that resolved node, including a node name against a NULL row.
    Omitting the request keeps the current node. A disabled node admits no new
    turn at all, even on an existing chat; only stop and monitor resolve it
    (with ``allow_disabled=True``). Images and files need a direct VM node.
    """
    from agent.chat_target import ChatTargetUnavailable, UnknownChatTarget, layout, resolve_target

    try:
        current = resolve_target(user_id, existing_target)
        resolved = None if requested is None else resolve_target(user_id, requested)
    except (UnknownChatTarget, ChatTargetUnavailable) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if existing and resolved is not None and resolved != current:
        raise HTTPException(
            status_code=422,
            detail=f"execution_target mismatch: chat is '{current}', got '{resolved}'",
        )
    effective = resolved if resolved is not None else current
    if has_images or has_files:
        try:
            node = layout(user_id, effective, use_cache=False)
        except (UnknownChatTarget, ChatTargetUnavailable) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if has_images and not node.supports_images:
            raise HTTPException(
                status_code=422,
                detail=f"image attachments are not supported on node '{effective}'",
            )
        if has_files and not node.supports_files:
            raise HTTPException(
                status_code=422,
                detail=f"file attachments are not supported on node '{effective}'",
            )
    return resolved


def stored_execution_target(admitted) -> Optional[str]:
    """NULL is the orchestrator; only a real node name is persisted."""
    if admitted is None or admitted in ("default", "ec2"):
        return None
    return admitted


def execution_target_detail(chat) -> dict:
    """Omit the node on an ordinary orchestrator chat. Return it for any other."""
    value = getattr(chat, "execution_target", None)
    if value and value not in ("ec2", "default"):
        return {"execution_target": value}
    return {}


def _has_image_request(images, image_uploads, image_upload_ids=None) -> bool:
    return bool(images or image_uploads or image_upload_ids)


def _has_file_request(attachment_upload_ids) -> bool:
    return bool(attachment_upload_ids)


async def _resolve_upload_paths(user_id: int, upload_ids, *, label: str, path_for_row) -> Optional[List[str]]:
    """Resolve owner-scoped saved upload ids to node paths for one message."""
    if not upload_ids:
        return None
    wanted = list(dict.fromkeys(upload_ids))
    rows = await asyncio.to_thread(uploads.get_many, user_id, wanted)
    by_id = {row["upload_id"]: row for row in rows}
    paths = []
    for upload_id in wanted:
        row = by_id.get(upload_id)
        if row is None:
            raise HTTPException(status_code=400, detail=f"{label} upload '{upload_id}' was not found")
        if row["status"] != "saved":
            raise HTTPException(
                status_code=409,
                detail=(
                    f"{label} '{row['filename']}' is {uploads.public_job(row)['state']}; "
                    "wait for it or retry the upload"
                ),
            )
        paths.append(path_for_row(row["dest_dir"], row["filename"]))
    return paths


async def resolve_attachment_files(user_id: int, attachment_upload_ids: Optional[List[str]]) -> Optional[List[str]]:
    """Resolve composer attachment upload ids to node paths for `Message.files`.

    One owner-scoped lookup covers the whole message. Every id must be one of
    the caller's own uploads and already placed on the node (`saved`): an
    unknown id is a 400 and a still-transferring one a 409, so a file is never
    dropped silently. Paths are server-composed from the upload row's own
    destination directory and filename.
    """
    return await _resolve_upload_paths(
        user_id, attachment_upload_ids, label="attachment",
        path_for_row=chat_attachment_path_from_upload,
    )


async def resolve_message_images(
    user_id: int, images, image_uploads, image_upload_ids, *, prefix: str = "upload", vm_config=None,
) -> Optional[List[str]]:
    """Combine explicit/inline images with saved composer image upload ids."""
    paths = resolve_message_image_paths(images, image_uploads, prefix=prefix, vm_config=vm_config) or []
    upload_paths = await _resolve_upload_paths(
        user_id, image_upload_ids, label="image",
        path_for_row=chat_image_path_from_upload,
    )
    merged = paths + (upload_paths or [])
    return merged or None


class AttachImageRequest(BaseModel):
    chat_id: str
    images: Optional[List[str]] = None
    vm_name: Optional[str] = None


def _latest_assistant_message(chat):
    for msg in reversed(chat.messages):
        if msg.role == "assistant":
            return msg
    return None


def _get_user_id(request: Request) -> int:
    return request.state.user_id


REASONING_EFFORT_LEVELS = {"low", "medium", "high", "xhigh", "max"}


def _admit_bot_pin(user_id: int, bot_name: Optional[str], bot_tier: Optional[str]) -> None:
    """Reject unresolved explicit names before uploads, chat writes, or enqueue."""
    if not bot_name:
        return
    from agent.config import resolve_pinned_bot_config
    try:
        config = resolve_pinned_bot_config(user_id, bot_name, tier=bot_tier)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if config is None:
        raise HTTPException(
            status_code=400,
            detail=f"bot '{bot_name}' is unknown, disabled, or outside the requested tier",
        )


def _reject_backend_on_existing(backend: Optional[str]) -> None:
    """A send that names a backend is creating a pin, never changing one."""
    if backend is not None:
        raise HTTPException(
            status_code=400,
            detail="backend is only allowed when creating a chat; this chat keeps its recorded backend",
        )


def _reject_provider_on_existing(provider_route: Optional[str]) -> None:
    """A send that names a provider route is creating a pin, never changing one."""
    if provider_route is not None:
        raise HTTPException(
            status_code=400,
            detail="provider is only allowed when creating a chat; this chat keeps its recorded provider route",
        )


def _reject_backend_version_on_existing(backend_version: Optional[str]) -> None:
    """A send that names a backend version is creating a pin, never changing one."""
    if backend_version is not None:
        raise HTTPException(
            status_code=400,
            detail="backend_version is only allowed when creating a new chat; this chat keeps its recorded backend version",
        )


def _admit_backend_version_pin(backend_version: Optional[str], *,
                               backend: Optional[str], new_chat: bool) -> Optional[str]:
    """Validate a creation-time backend version pin (todo 4974).

    Only dsh supports versioned installs, and the version is a pin on a new
    chat only: an existing chat keeps its recorded version.
    """
    if backend_version is None:
        return None
    if not new_chat:
        raise HTTPException(
            status_code=400,
            detail="backend_version is only allowed when creating a new chat (--new); this chat keeps its recorded backend version",
        )
    if backend != "dsh":
        raise HTTPException(
            status_code=400,
            detail="backend_version requires an explicit dsh backend (--backend dsh)",
        )
    from agent.dsh import validate_dsh_version
    try:
        return validate_dsh_version(backend_version)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _creation_auth_mode(user_id: int, execution_target: Optional[str]) -> str:
    from agent.chat_target import layout
    return layout(user_id, execution_target).auth_mode or "relay"


def _new_chat_backend(user_id: int, *, bot_name: Optional[str], bot_tier: Optional[str],
                      requested: Optional[str], execution_target: Optional[str]) -> Optional[str]:
    """Backend to store on a new row, or None when the first run pins the preferred."""
    from agent.config import BackendRequestError, resolve_creation_backend
    try:
        return resolve_creation_backend(
            user_id, bot_name=bot_name, tier=bot_tier, requested=requested,
            auth_mode=_creation_auth_mode(user_id, execution_target),
        )
    except (BackendRequestError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _admit_provider_pin(user_id: int, provider: Optional[str], *, bot_name: Optional[str],
                        bot_tier: Optional[str], backend: Optional[str],
                        execution_target: Optional[str]) -> Optional[str]:
    """Validate a creation-time provider pin against the explicitly named bot."""
    if provider is None:
        return None
    if not bot_name:
        raise HTTPException(
            status_code=400,
            detail="provider is only allowed with an explicit bot (bot_name)",
        )
    from agent.config import resolve_pinned_bot_config
    from storage.dto.bot import preferred_backend
    from storage.service.llm_routing import resolve_provider_pin
    auth_mode = _creation_auth_mode(user_id, execution_target)
    try:
        config = resolve_pinned_bot_config(user_id, bot_name, tier=bot_tier, auth_mode=auth_mode)
        if config is None:
            raise ValueError(f"bot '{bot_name}' is unknown, disabled, or outside the requested tier")
        effective_backend = backend or preferred_backend(config)
        return resolve_provider_pin(config, provider, effective_backend)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _admit_chat_backend(user_id: int, chat, bot_name: Optional[str], bot_tier: Optional[str]) -> None:
    """Reject a continuation that would leave the chat's stored backend.

    Skipped while the chat is running (that message steers the in-flight turn)
    and when the chat has no stored backend. An explicit pin on another
    backend is a 409. An unpinned continuation whose stored bot now resolves
    to another backend, or whose same-backend pool is empty, is the same 409.
    A deleted stored bot that still has a same-backend substitute is allowed.
    """
    if chat is None or getattr(chat, "running", False) or not getattr(chat, "backend", None):
        return
    from agent.config import (
        BackendMismatchError,
        resolve_continuation_bot_config,
        resolve_pinned_bot_config,
    )
    from storage.dto.bot import backend_entries_of, entry_names
    stored_bot = getattr(chat, "bot_name", None)
    if bot_name and bot_name != stored_bot:
        pinned = resolve_pinned_bot_config(user_id, bot_name, tier=bot_tier)
        if pinned is None:
            return
        if chat.backend not in entry_names(pinned):
            raise HTTPException(
                status_code=409,
                detail=str(BackendMismatchError(
                    chat_id=chat.id, chat_backend=chat.backend,
                    bot_name=pinned.name, entries=backend_entries_of(pinned),
                )),
            )
        return
    try:
        resolve_continuation_bot_config(
            user_id, chat.id, chat_backend=chat.backend, bot_name=stored_bot, tier=bot_tier,
        )
    except BackendMismatchError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _admit_launch_effort(user_id: int, effort: Optional[str], *, chat=None, bot_name: Optional[str] = None, bot_tier: Optional[str] = None, backend: Optional[str] = None) -> None:
    """Reject an effort the launch bot cannot run before any chat write.

    A running chat never reaches this check: effort on a live run is already
    refused with 409 before the message is appended.
    """
    if effort is None or (chat is not None and getattr(chat, "running", False)):
        return
    from agent.config import EffortCapabilityError, preflight_launch_effort
    try:
        preflight_launch_effort(user_id, effort, chat=chat, bot_name=bot_name, bot_tier=bot_tier, backend=backend)
    except (EffortCapabilityError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _normalize_reasoning_effort(reasoning_effort: Optional[str]) -> Optional[str]:
    if reasoning_effort is None:
        return None
    normalized = reasoning_effort.lower()
    if normalized not in REASONING_EFFORT_LEVELS:
        raise HTTPException(
            status_code=400,
            detail="reasoning_effort must be one of: low, medium, high, xhigh, max",
        )
    return normalized


def _message_voice(takes: Optional[List[VoiceTakeRef]]) -> Optional[dict]:
    """The `messages[].voice` payload: every take, or None for text only."""
    if not takes:
        return None
    return {"takes": [{"take_id": t.take_id, "duration_ms": t.duration_ms} for t in takes]}


def _message_dict(role: str, content: str, images: Optional[List[str]] = None, reasoning_effort: Optional[str] = None, voice: Optional[dict] = None, files: Optional[List[str]] = None) -> dict:
    data = {
        "role": role,
        "content": content,
        "timestamp": get_utc_iso8601_timestamp(),
        "unix_timestamp": get_unix_timestamp(),
        "id": generate_message_id(),
    }
    if images:
        data["images"] = images
    if files:
        data["files"] = files
    if voice:
        data["voice"] = voice
    if reasoning_effort is not None:
        data["reasoning_effort"] = _normalize_reasoning_effort(reasoning_effort)
    return data


@router.get("/bot-options")
def get_bot_options(request: Request):
    return [
        {
            "name": config.name,
            "backend": config.backend or config.api_type,
            "model": config.model,
        }
        for config in bot_service.list_configs(_get_user_id(request))
    ]


@router.get("/bot-resolution")
def get_bot_resolution(
    request: Request,
    role: Optional[str] = None,
    skill: Optional[str] = None,
    trace_id: Optional[str] = None,
    on: Optional[str] = None,
):
    """Preview the recommended bot for a new chat (todos 4578 / 4588 / 4727 / 4893).

    A dispatcher that would otherwise assess a tier calls this first; when a
    bot name comes back it passes it as --bot and omits --tier. This is an
    explicit resolution step: a new chat that does not pass --bot keeps the
    worker default. The probe carries the chat metadata the resolver reads; the
    bot follows the trace's open todo tag: ``urgent`` selects ``fast``,
    ``not-urgent`` selects ``slow``, and no tag (including no trace, a closed
    todo or an unreadable todo) resolves to ``default``; ``default`` is also
    the fallback when the policy is off or invalid or the selected policy bot is
    unavailable. The tag is echoed as ``tag`` next to the diagnostic ``class``.
    ``source`` says where the name came from (``policy`` / ``default``), or
    ``none`` for the empty answer a subscription node keeps. The subscription
    meter never changes the bot name; new or newly active untagged todos may
    receive ``urgent``/``not-urgent`` from the server-side auto-tagging rule
    (priority ``high`` -> ``urgent`` only when the policy ``fast`` bot has a
    healthy positive-weight subscription route; priority ``low`` ->
    ``not-urgent`` only when the ``slow`` bot does; ``medium`` / ``none`` /
    unset stay untagged), while an untagged todo still resolves to ``default``.
    Each policy bot uses its own subscription or paid routes internally.
    """
    from storage.service import bot_resolution

    user_id = _get_user_id(request)
    probe = {"role": role, "skill": skill, "trace_id": trace_id, "execution_target": on}
    decision = bot_resolution.resolve_new_chat(user_id, probe)
    return {
        "bot": decision["bot"] if decision else None,
        "source": decision["source"] if decision else "none",
        "class": bot_resolution.classify_chat(probe),
        "tag": bot_resolution.trace_tag(user_id, trace_id),
        "policy": bot_resolution.load_policy(user_id),
    }


def _prepare_create_chat(user_id: int, req: CreateChatRequest):
    _admit_bot_pin(user_id, req.bot_name, req.bot_tier)
    reasoning_effort = _normalize_reasoning_effort(req.reasoning_effort)
    # Reject an unsupported effort before image upload or any chat write.
    _admit_launch_effort(
        user_id, reasoning_effort,
        bot_name=req.bot_name, bot_tier=req.bot_tier, backend=req.backend,
    )
    # Caller-supplied ids: single attempt, ChatIdCollision → 409.
    # Generated ids: create_chat retries allocate+insert on race (no pre-mint).
    admitted = admit_execution_target(
        user_id, req.execution_target, None,
        _has_image_request(req.images, req.image_uploads, req.image_upload_ids),
        has_files=_has_file_request(req.attachment_upload_ids),
    )
    pinned_backend = _new_chat_backend(
        user_id, bot_name=req.bot_name, bot_tier=req.bot_tier, requested=req.backend,
        execution_target=req.execution_target,
    )
    pinned_backend_version = _admit_backend_version_pin(
        req.backend_version, backend=req.backend, new_chat=True,
    )
    pinned_provider = _admit_provider_pin(
        user_id, req.provider_route, bot_name=req.bot_name, bot_tier=req.bot_tier,
        backend=pinned_backend or req.backend, execution_target=req.execution_target,
    )
    from agent.config import resolve_vm_config
    vm_config = resolve_vm_config(user_id, req.vm_name, work_dir=req.work_dir)
    return (
        reasoning_effort, admitted, pinned_backend, pinned_backend_version,
        pinned_provider, vm_config,
    )


@router.post("")
async def post_create_chat(req: CreateChatRequest, request: Request):
    user_id = _get_user_id(request)
    (
        reasoning_effort, admitted, pinned_backend, pinned_backend_version,
        pinned_provider, vm_config,
    ) = await asyncio.to_thread(_prepare_create_chat, user_id, req)
    images = await resolve_message_images(
        user_id, req.images, req.image_uploads, req.image_upload_ids,
        prefix="chat-upload", vm_config=vm_config,
    )
    files = await resolve_attachment_files(user_id, req.attachment_upload_ids)

    # Build user message
    user_msg = Message.from_dict(_message_dict("user", req.prompt, images, req.reasoning_effort, _message_voice(req.voice_takes), files=files))

    try:
        chat = await chat_service.create_chat(
            user_id,
            messages=[user_msg],
            chat_id=req.chat_id,
        )
    except ChatIdCollision as exc:
        raise HTTPException(status_code=409, detail=f"chat_id '{exc.chat_id}' already exists") from exc

    # Set running immediately so frontend shows running state without waiting for worker.
    # A real node name is written before enqueue; NULL stays the orchestrator default.
    chat.running = True
    if pinned_backend:
        chat.backend = pinned_backend
    if pinned_backend_version:
        chat.backend_version = pinned_backend_version
    if pinned_provider:
        chat.provider_route = pinned_provider
        chat.provider_route_explicit = True
    stored_target = stored_execution_target(admitted)
    if stored_target:
        chat.execution_target = stored_target
    from storage.repository import chat as chat_repo
    await chat_repo.save_chat(user_id, chat)

    await asyncio.to_thread(
        send_chat_message, chat.id, bot_name=req.bot_name, bot_tier=req.bot_tier,
        user_id=user_id, vm_name=req.vm_name, work_dir=req.work_dir,
        post_hooks=req.post_hooks,
    )
    return CreateChatResponse(chat_id=chat.id)


class AuthorizeAttachmentRequest(BaseModel):
    """One composer file the browser wants to stage for a chat (todo 4642).

    The server owns the destination directory: the browser names the batch,
    file, size and checksum only. An existing chat contributes its own node;
    a new chat passes the one it will launch on.
    """

    model_config = ConfigDict(extra="forbid")
    batch_id: str
    filename: str
    size_bytes: StrictInt
    checksum_sha256_b64: str
    chat_id: Optional[str] = None
    execution_target: Optional[str] = None
    overwrite_ack: StrictBool = False
    kind: Literal["file", "image"] = "file"


@router.post("/attachments/authorize")
async def post_authorize_attachment(req: AuthorizeAttachmentRequest, request: Request):
    """Authorize one composer file for placement on the chat's node.

    Reuses the `/api/upload` control plane end to end: this route only proves
    the chat's node can receive files and supplies the server-composed
    destination. Bytes then go browser -> signed file service or control-plane
    multipart route, which places them on the node directly. Polling and retry
    stay on `/api/upload/active` and `/api/upload/{id}/retry`.
    """
    user_id = _get_user_id(request)
    chat = None
    if req.chat_id:
        chat = await chat_service.get_chat(user_id, req.chat_id)
        if chat is None:
            raise HTTPException(status_code=404, detail="chat not found")
    admit_execution_target(
        user_id, req.execution_target, chat.execution_target if chat else None,
        req.kind == "image", has_files=True, existing=chat is not None,
    )
    public_user_id = users.get_live_public_user_id(user_id)
    if not public_user_id:
        raise HTTPException(status_code=401, detail="The authenticated user was not found.")
    if req.kind == "image":
        validate_chat_image_upload(req.filename, req.size_bytes)
    try:
        dest_dir = chat_image_dest(req.batch_id) if req.kind == "image" else chat_attachment_dest(req.batch_id)
        return await asyncio.to_thread(
            uploads.authorize, public_user_id,
            batch_id=req.batch_id, filename=req.filename, size_bytes=req.size_bytes,
            checksum_sha256_b64=req.checksum_sha256_b64, dest_dir=dest_dir, vm_name="default",
            work_dir=getattr(chat, "work_dir", None), overwrite_ack=req.overwrite_ack,
        )
    except uploads.UploadError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


def _is_dispatch_shaped(req: SendMessageRequest) -> bool:
    """A request is dispatch-shaped iff it carries any cross-skill targeting/trace field.

    Dispatch-shaped requests get the `[trace:... to_chat:...]` prefix, root-role
    rejection, role/skill stamping, and may create a chat without an explicit
    chat_id. Non-dispatch requests (web send, `y chat -i`) require chat_id and
    behave exactly like the pre-unification `/message` route.
    """
    return bool(
        req.trace_id or req.from_role or req.from_chat_id or req.role or req.tag
        or req.identity or req.topic or req.from_topic or req.skill or req.force_new
        or req.backend_version
    )


def _reject_pasted_trace_prefix(prompt: str) -> None:
    """A pasted `[trace:...]` prefix is the dispatch harness's job, not the caller's.

    Rejected only on dispatch-shaped sends and wakeup registration. A plain web
    send may quote that text.
    """
    if (prompt or "").lstrip().startswith("[trace:"):
        raise HTTPException(
            status_code=400,
            detail="prompt must not start with a [trace: prefix; the dispatch harness adds it",
        )


def _resolve_skill(skill: Optional[str], role: Optional[str]) -> Optional[str]:
    """Skill defaults to role for non-root roles; explicit skill overrides."""
    if skill:
        return skill
    if role and role != "manager":
        return role
    return None


async def _deliver_entry_web_message(user_id: int, entry_chat_row, req: SendMessageRequest, reasoning_effort):
    """Web input on the entry chat: route, record, forward, and write back."""
    from agent.config import resolve_vm_config
    from storage.service import notice_text
    from storage.service import user_preference as user_pref_service
    from storage.service.inbound_route import (
        resolve_todo_route, usage_notice, validate_tag_route,
    )
    from storage.service.reply_route import split_inbound_route

    text = req.prompt or ""
    has_media = (
        _has_image_request(req.images, req.image_uploads, req.image_upload_ids)
        or _has_file_request(req.attachment_upload_ids)
    )
    if not text.strip() and not has_media:
        raise HTTPException(status_code=400, detail="prompt is required")

    vm_config = resolve_vm_config(user_id, req.vm_name)
    images = await resolve_message_images(
        user_id, req.images, req.image_uploads, req.image_upload_ids,
        prefix="chat-upload", vm_config=vm_config,
    )
    files = await resolve_attachment_files(user_id, req.attachment_upload_ids)
    voice = _message_voice(req.voice_takes)

    language = user_pref_service.get_language(user_id)
    route = split_inbound_route(text)
    body_text = route.body if route.kind else text
    reply_route = entry_chat_service.default_reply_route()
    target_chat = None
    notice = None
    status_code = 404
    failure_reason = "route_not_found"

    if route.kind == "chat":
        reply_route = {"kind": "chat", "chat_id": route.ref}
        if not body_text.strip() and not has_media:
            notice = f"Usage: /{route.ref} <message>"
            status_code, failure_reason = 400, "route_failed"
        else:
            target_chat = await chat_service.get_chat(user_id, route.ref)
            if target_chat is None:
                notice = notice_text.notice(
                    "route_chat_not_found", language, chat_id=route.ref)
    elif route.kind == "todo":
        reply_route = {"kind": "todo", "todo_id": route.ref}
        if not body_text.strip() and not has_media:
            notice = usage_notice(route.ref)
            status_code, failure_reason = 400, "route_failed"
        else:
            target_chat, notice = await resolve_todo_route(user_id, route.ref)
    elif route.kind == "tag":
        normalized_tag, tag_notice = validate_tag_route(user_id, route.ref)
        if normalized_tag:
            reply_route = {"kind": "manager", "manager_identity": normalized_tag}
        if tag_notice:
            notice = tag_notice
            status_code, failure_reason = 400, "route_not_found"
        elif not body_text.strip() and not has_media:
            notice = notice_text.notice("tag_usage", language, tag=normalized_tag)
            status_code, failure_reason = 400, "route_failed"
        else:
            target_chat = await chat_service.ensure_manager_session(user_id, normalized_tag)
    else:
        target_chat = await chat_service.ensure_manager_session(
            user_id, chat_service.GENERAL_MANAGER_IDENTITY,
        )

    recorded = await asyncio.to_thread(
        entry_chat_service.record_inbound_sync,
        user_id,
        content=text,
        source="web",
        images=images,
        files=files,
        voice=voice,
        reply_route=reply_route,
        delivery=entry_chat_service.delivery_payload("received"),
    )
    if notice is not None or target_chat is None:
        if recorded:
            await asyncio.to_thread(
                entry_chat_service.update_message_sync, user_id, recorded.id,
                delivery=entry_chat_service.delivery_payload(
                    "failed", failure_reason=failure_reason,
                ),
            )
        raise HTTPException(status_code=status_code, detail=notice or "route failed")

    try:
        await chat_service.deliver_user_message(
            user_id, target_chat, body_text, human_reply=True,
            images=images, files=files, voice=voice,
            reasoning_effort=reasoning_effort, source="entry",
            trace_id=target_chat.trace_id, role=target_chat.role,
            skill=target_chat.skill, work_dir=target_chat.work_dir,
        )
    except chat_service.resume_gate.ChatReadOnly as exc:
        if recorded:
            await asyncio.to_thread(
                entry_chat_service.update_message_sync, user_id, recorded.id,
                delivery=entry_chat_service.delivery_payload(
                    "failed", failure_reason="read_only",
                ),
            )
        raise HTTPException(status_code=409, detail=exc.detail()) from exc
    except Exception:
        if recorded:
            await asyncio.to_thread(
                entry_chat_service.update_message_sync, user_id, recorded.id,
                delivery=entry_chat_service.delivery_payload(
                    "failed", failure_reason="route_failed",
                ),
            )
        raise

    return SendMessageResponse(chat_id=entry_chat_row.id)


@router.post("/message")
async def post_send_message(req: SendMessageRequest, request: Request):
    """Union delivery route: plain web/CLI send, and cross-skill `y chat` dispatch.

    Non-dispatch-shaped requests behave exactly like the pre-unification
    `/message` route (chat_id required, no prefix, owner-scoped lookup).
    Dispatch-shaped requests behave like the former `/notify` route (target
    resolution by chat_id > role+trace > new, trace-prefix injection,
    root-role rejection, role/skill stamping) but now share the single
    `deliver_user_message` accept-body primitive instead of duplicating it.
    """
    user_id = _get_user_id(request)
    _admit_bot_pin(user_id, req.bot_name, req.bot_tier)
    dispatch_shaped = _is_dispatch_shaped(req)
    if req.callback is not None and not dispatch_shaped:
        raise HTTPException(
            status_code=400,
            detail="callback is only allowed on dispatch-shaped chat messages",
        )
    reasoning_effort = _normalize_reasoning_effort(req.reasoning_effort)

    if req.resume_work is not None:
        raise HTTPException(
            status_code=400,
            detail="resume_work is removed; use y todo status <id> active / POST /api/todo/status",
        )

    if req.launch_env is not None and (req.chat_id or not dispatch_shaped):
        raise HTTPException(status_code=400, detail="launch_env is only allowed for new chats; use --new")

    if not dispatch_shaped:
        if not req.chat_id:
            raise HTTPException(status_code=400, detail="chat_id is required")
        chat = await chat_service.get_chat(user_id, req.chat_id)
        if chat is None:
            raise HTTPException(status_code=404, detail="chat not found")
        if chat.role == ENTRY_ROLE:
            return await _deliver_entry_web_message(user_id, chat, req, reasoning_effort)
        _reject_backend_on_existing(req.backend)
        _reject_provider_on_existing(req.provider_route)
        _reject_backend_version_on_existing(req.backend_version)
        _admit_chat_backend(user_id, chat, req.bot_name, req.bot_tier)

        # Resolve work_dir: use existing chat.work_dir if not provided, validate if provided
        work_dir = req.work_dir
        if chat.work_dir:
            if work_dir and work_dir != chat.work_dir:
                raise HTTPException(status_code=400, detail=f"work_dir mismatch: chat has '{chat.work_dir}', got '{work_dir}'")
            if not work_dir:
                work_dir = chat.work_dir

        _admit_launch_effort(user_id, reasoning_effort, chat=chat, bot_name=req.bot_name, bot_tier=req.bot_tier)
        admit_execution_target(
            user_id, req.execution_target, chat.execution_target,
            _has_image_request(req.images, req.image_uploads, req.image_upload_ids),
            has_files=_has_file_request(req.attachment_upload_ids), existing=True,
        )

        from agent.config import resolve_vm_config
        vm_config = resolve_vm_config(user_id, req.vm_name, work_dir=work_dir)
        images = await resolve_message_images(
            user_id, req.images, req.image_uploads, req.image_upload_ids,
            prefix="chat-upload", vm_config=vm_config,
        )
        files = await resolve_attachment_files(user_id, req.attachment_upload_ids)

        from storage.repository.chat import EffortOnRunningChat
        try:
            chat = await chat_service.deliver_user_message(
                user_id, chat, req.prompt, human_reply=True,
                images=images, files=files, voice=_message_voice(req.voice_takes),
                reasoning_effort=reasoning_effort,
                bot_name=req.bot_name, bot_tier=req.bot_tier,
                vm_name=req.vm_name, work_dir=work_dir, post_hooks=req.post_hooks,
            )
        except chat_service.resume_gate.ChatReadOnly as exc:
            raise HTTPException(status_code=409, detail=exc.detail()) from exc
        except EffortOnRunningChat as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return SendMessageResponse(chat_id=chat.id, trace_id=chat.trace_id)

    pinned_backend_version = _admit_backend_version_pin(
        req.backend_version, backend=req.backend, new_chat=bool(req.force_new),
    )

    # Manager tag identity without --new is a one-way internal message to
    # another Manager (general or any registered tag, todo 4959, 5051, 5190,
    # 5197): any active Manager or leader may send; reuse that identity's active
    # session (creating it only for the general Manager source) and deliver the
    # message without a dispatch trace prefix or callback target.
    if req.tag is not None and req.identity is not None:
        raise HTTPException(
            status_code=400,
            detail="tag and identity are aliases; provide only one",
        )
    requested_identity = req.tag if req.tag is not None else req.identity
    if requested_identity is not None and not req.force_new:
        if req.role not in (None, "manager"):
            raise HTTPException(status_code=400, detail="tag identity requires the manager role")
        if req.chat_id:
            raise HTTPException(status_code=400, detail="tag identity is not allowed with chat_id")
        if req.launch_env is not None:
            raise HTTPException(status_code=400, detail="launch_env is only allowed for new chats; use --new")
        if req.skill and chat_service.canonical_skill_name(req.skill) != chat_service.TAG_MANAGER_SKILL:
            raise HTTPException(
                status_code=400,
                detail="tag Manager sessions always load the tag-manager skill",
            )
        if req.callback is not None:
            raise HTTPException(status_code=400, detail="callback is not allowed on tag handoffs")
        _reject_pasted_trace_prefix(req.prompt)
        from storage.service import vm_config as vm_service
        try:
            result = await chat_service.handoff_manager_conversation(
                user_id, req.from_chat_id, requested_identity, req.prompt,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (chat_service.ManagerIdentityError, chat_service.ManagerHandoffError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except chat_service.resume_gate.ChatReadOnly as exc:
            raise HTTPException(status_code=409, detail=exc.detail()) from exc
        except vm_service.ChatDispatchDisabled as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return SendMessageResponse(chat_id=result["to_chat_id"])

    # Dispatch-shaped: cross-skill `y chat` targeting (formerly /notify).
    _reject_pasted_trace_prefix(req.prompt)
    dispatch_prompt = append_callback_marker(req.prompt, req.callback)
    role = req.role
    if role == ENTRY_ROLE:
        raise HTTPException(status_code=400, detail="entry chats are not dispatchable")
    identity = None
    if requested_identity is not None:
        if req.role not in (None, "manager"):
            raise HTTPException(status_code=400, detail="tag identity requires the manager role")
        if req.chat_id:
            raise HTTPException(status_code=400, detail="tag identity is not allowed with chat_id")
        try:
            identity = chat_service.validate_manager_identity(user_id, requested_identity)
        except chat_service.ManagerIdentityError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        role = "manager"
    skill = _resolve_skill(req.skill, role)
    if identity and identity != chat_service.GENERAL_MANAGER_IDENTITY:
        if req.skill and chat_service.canonical_skill_name(req.skill) != chat_service.TAG_MANAGER_SKILL:
            raise HTTPException(
                status_code=400,
                detail="tag Manager sessions always load the tag-manager skill",
            )
        skill = chat_service.TAG_MANAGER_SKILL

    # Resolve target chat: explicit chat_id > role+trace lookup > same-phase
    # worker reuse (role-free, unless force_new) > new.
    # Do not pre-mint a generated id: create_chat retries allocate+insert, and
    # the final id must land in the to_chat: prefix (built after create).
    existing_chat = None
    chat_id = None
    if req.chat_id:
        existing_chat = await chat_service.get_chat(user_id, req.chat_id)
        if not existing_chat:
            raise HTTPException(status_code=404, detail=f"chat_id '{req.chat_id}' not found")
        if existing_chat.role == ENTRY_ROLE:
            return await _deliver_entry_web_message(user_id, existing_chat, req, reasoning_effort)
        if role and existing_chat.role != role:
            raise HTTPException(
                status_code=400,
                detail=f"role mismatch: chat '{req.chat_id}' belongs to role '{existing_chat.role}', got '{role}'. Use --new to create a new chat, or omit --chat-id to let the system find the right one."
            )
        chat_id = req.chat_id
    elif role and req.trace_id and not req.force_new:
        from storage.repository.chat import find_chat_by_role_and_trace
        found = await asyncio.to_thread(find_chat_by_role_and_trace, user_id, role, req.trace_id)
        if found:
            chat_id = found.id
            existing_chat = await chat_service.get_chat(user_id, chat_id)

    try:
        chat_service.validate_dispatch_target(existing_chat, role=role, force_new=req.force_new)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if existing_chat is not None:
        _reject_backend_on_existing(req.backend)
        _reject_provider_on_existing(req.provider_route)
        _reject_backend_version_on_existing(req.backend_version)
    _admit_launch_effort(
        user_id, reasoning_effort, chat=existing_chat, bot_name=req.bot_name, bot_tier=req.bot_tier,
        backend=None if existing_chat else req.backend,
    )

    def _dispatch_content(to_chat_id: str) -> str:
        source_chat_id = chat_service.dispatch_handoff_source(
            req.from_chat_id, force_new=bool(req.force_new),
            from_role=req.from_role, role=role,
        )
        content = chat_service.attach_handoff_source(
            dispatch_prompt, source_chat_id, after_prefix=True,
        )
        return chat_service.dispatch_content(
            content, to_chat_id, trace_id=req.trace_id, from_role=req.from_role,
            role=role, from_chat_id=req.from_chat_id,
        )

    vm_work_dir = req.work_dir or (existing_chat.work_dir if existing_chat else None)
    from agent.config import resolve_vm_config
    vm_config = resolve_vm_config(user_id, work_dir=vm_work_dir)
    has_images = _has_image_request(req.images, req.image_uploads, req.image_upload_ids)
    has_files = _has_file_request(req.attachment_upload_ids)

    # Resolve work_dir and append/create chat
    work_dir = req.work_dir
    from storage.repository import chat as chat_repo
    from storage.repository.chat import EffortOnRunningChat

    async def deliver_existing(target):
        _reject_backend_on_existing(req.backend)
        _reject_provider_on_existing(req.provider_route)
        _reject_backend_version_on_existing(req.backend_version)
        _admit_chat_backend(user_id, target, req.bot_name, req.bot_tier)
        if req.launch_env is not None:
            raise HTTPException(status_code=400, detail="launch_env is only allowed for new chats; use --new")
        admit_execution_target(user_id, req.execution_target, target.execution_target, has_images,
                               has_files=has_files, existing=True)
        images = await resolve_message_images(
            user_id, req.images, req.image_uploads, req.image_upload_ids,
            prefix="chat-upload", vm_config=vm_config,
        )
        files = await resolve_attachment_files(user_id, req.attachment_upload_ids)
        current_limit, pending_limit = chat_service.resume_gate.limit_bounds(
            user_id, target, req.bot_name, req.bot_tier,
        )
        handoff_state, handoff_warning = chat_service.build_target_reuse_check(
            target, from_chat_id=req.from_chat_id, from_role=req.from_role,
            limit=chat_service.resume_gate.pick_limit(
                current_limit, pending_limit, target.prompt_tokens(),
            ),
        )
        resolved = work_dir
        if req.trace_id and target.trace_id and req.trace_id != target.trace_id:
            raise HTTPException(status_code=400, detail="Chat trace_id mismatch")
        if target.work_dir:
            if resolved and resolved != target.work_dir:
                raise HTTPException(status_code=400, detail=f"work_dir mismatch: existing chat '{target.id}' has work_dir '{target.work_dir}', got '{resolved}'. Use --new to create a new chat with the new work_dir.")
            if not resolved:
                resolved = target.work_dir
        self_dispatch = chat_service.self_dispatch_error(target, req.from_chat_id)
        if self_dispatch:
            logger.warning(
                "chat_self_dispatch_rejected chat_id={} trace_id={}",
                target.id, req.trace_id,
            )
            raise HTTPException(status_code=400, detail=self_dispatch)
        try:
            delivered = await chat_service.deliver_dispatch(
                user_id, target, dispatch_prompt,
                from_chat_id=req.from_chat_id, from_role=req.from_role,
                images=images, files=files, voice=_message_voice(req.voice_takes),
                reasoning_effort=reasoning_effort,
                bot_name=req.bot_name, bot_tier=req.bot_tier,
                work_dir=resolved, trace_id=req.trace_id, role=role, skill=skill,
            )
        except chat_service.resume_gate.ChatReadOnly as exc:
            raise HTTPException(status_code=409, detail=exc.detail()) from exc
        except EffortOnRunningChat as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return SendMessageResponse(
            chat_id=delivered.id, trace_id=req.trace_id,
            handoff_state=handoff_state, handoff_warning=handoff_warning,
        )

    if existing_chat:
        return await deliver_existing(existing_chat)

    phase = chat_service.derive_phase(req.prompt, skill)
    if role is None and not req.force_new and req.trace_id and work_dir and phase:
        candidate = None
        try:
            candidate = chat_service.find_phase_worker(user_id, req.trace_id, phase, work_dir)
        except Exception as exc:
            logger.warning(
                "Phase-worker lookup failed for trace_id={} phase={}: {}",
                req.trace_id, phase, exc,
            )
        if candidate:
            target = await chat_service.get_chat(user_id, candidate["chat_id"])
            if target:
                logger.info(
                    "Reusing phase worker chat_id={} phase={} trace_id={}",
                    target.id, phase, req.trace_id,
                )
                _admit_launch_effort(
                    user_id, reasoning_effort, chat=target,
                    bot_name=req.bot_name, bot_tier=req.bot_tier,
                )
                return await deliver_existing(target)

    # Manager creation permission gate (todo 5197): only gateway/user entry
    # (no from_chat_id), the active general Manager, or the same identity's
    # --new self restart may create a Manager session.
    if role == "manager":
        source = None
        if req.from_chat_id:
            source = await chat_service.get_chat(user_id, req.from_chat_id)
            if source is None:
                raise HTTPException(
                    status_code=400, detail=f"source chat '{req.from_chat_id}' not found",
                )
        creation_error = chat_service.manager_creation_error(
            source_present=bool(req.from_chat_id),
            source_role=effective_role(source.role, source.topic) if source else None,
            source_identity=chat_service.effective_manager_identity(source) if source else "",
            target_identity=identity or chat_service.GENERAL_MANAGER_IDENTITY,
            source_is_routine=bool(source and source.routine_id),
        )
        if creation_error:
            raise HTTPException(status_code=400, detail=creation_error)

    # create_chat mints + inserts with race retry; rebuild the message so
    # to_chat: matches the final id.
    admitted = admit_execution_target(user_id, req.execution_target, None, has_images, has_files=has_files)
    pinned_backend = _new_chat_backend(
        user_id, bot_name=req.bot_name, bot_tier=req.bot_tier, requested=req.backend,
        execution_target=req.execution_target,
    )
    pinned_provider = _admit_provider_pin(
        user_id, req.provider_route, bot_name=req.bot_name, bot_tier=req.bot_tier,
        backend=pinned_backend or req.backend, execution_target=req.execution_target,
    )
    images = await resolve_message_images(
        user_id, req.images, req.image_uploads, req.image_upload_ids,
        prefix="chat-upload", vm_config=vm_config,
    )
    files = await resolve_attachment_files(user_id, req.attachment_upload_ids)
    voice = _message_voice(req.voice_takes)

    def build(new_id: str):
        user_msg = Message.from_dict(
            _message_dict("user", _dispatch_content(new_id), images, reasoning_effort, voice, files=files)
        )
        chat = Chat(
            id=new_id,
            create_time=get_utc_iso8601_timestamp(),
            update_time=get_utc_iso8601_timestamp(),
            messages=[user_msg],
            role=role,
            manager_identity=(
                identity or (chat_service.GENERAL_MANAGER_IDENTITY if role == "manager" else None)
            ),
            trace_id=req.trace_id if role != "manager" else None,
            skill=skill,
            work_dir=work_dir,
            execution_target=stored_execution_target(admitted),
            launch_env=req.launch_env,
            backend=pinned_backend,
            backend_version=pinned_backend_version,
            provider_route=pinned_provider,
            provider_route_explicit=bool(pinned_provider),
            running=True,
        )
        return chat

    # Use insert_generated_chat so role/skill/running land on the first write
    # and the allocate+insert race is retried (plan 3131 D3).
    chat = await chat_service.insert_generated_chat(user_id, build)
    chat_id = chat.id

    # Singleton root identity: a new root chat releases only the previous
    # active chat of the same Manager identity (todo 4959).
    if role == "manager":
        manager_identity = chat.manager_identity or chat_service.GENERAL_MANAGER_IDENTITY
        released = await asyncio.to_thread(
            chat_repo.release_role,
            user_id, role, except_chat_id=chat_id, identity=manager_identity,
        )
        if released:
            logger.info(
                "Released role '{}' identity '{}' from {} previous chat(s) on new claim by {}",
                role, manager_identity, released, chat_id,
            )
        await asyncio.to_thread(chat_service.tag_manager_chat, user_id, chat)

    await asyncio.to_thread(
        send_chat_message, chat_id, bot_name=req.bot_name, bot_tier=req.bot_tier,
        user_id=user_id, work_dir=work_dir, trace_id=req.trace_id, role=role, skill=skill,
    )

    return SendMessageResponse(
        chat_id=chat_id,
        trace_id=req.trace_id,
    )


@router.get("/entry")
async def get_entry_chat(request: Request):
    """Return (or create) the current user's latest entry chat id."""
    user_id = _get_user_id(request)
    chat = await entry_chat_service.ensure_entry_chat(user_id)
    return {"chat_id": chat.id, "role": ENTRY_ROLE}


@router.post("/manager/ensure")
async def post_ensure_manager(req: EnsureManagerRequest, request: Request):
    """Return the active Manager session for a tag, creating it if absent (todo 4959, 5051)."""
    if (req.tag is None) == (req.identity is None):
        raise HTTPException(status_code=400, detail="provide exactly one of tag or identity")
    user_id = _get_user_id(request)
    requested_tag = req.tag if req.tag is not None else req.identity
    try:
        chat = await chat_service.ensure_manager_session(user_id, requested_tag)
    except chat_service.ManagerIdentityError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    identity = chat_service.effective_manager_identity(chat)
    return {
        "chat_id": chat.id,
        "manager_identity": identity,
        "manager_tag": chat_service.manager_identity_tag(identity),
    }


@router.post("/attach-image")
async def post_attach_image(req: AttachImageRequest, request: Request):
    user_id = _get_user_id(request)
    chat = await chat_service.get_chat(user_id, req.chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="chat not found")

    images = resolve_message_image_paths(req.images, None, prefix="attach")
    if not images:
        raise HTTPException(status_code=400, detail="at least one image is required")

    target = _latest_assistant_message(chat)
    if target is None:
        raise HTTPException(status_code=409, detail="no assistant message yet to attach to")

    existing = list(target.images or [])
    seen = set(existing)
    added = []
    for image_path in images:
        if image_path in seen:
            continue
        existing.append(image_path)
        added.append(image_path)
        seen.add(image_path)
    target.images = existing

    from storage.repository import chat as chat_repo
    await chat_repo.save_chat_by_id(chat)
    return {"ok": True, "chat_id": req.chat_id, "count": len(added), "images": existing, "telegram_delivered_images": []}


@router.post("/stop")
async def post_stop_chat(req: StopChatRequest, request: Request):
    user_id = _get_user_id(request)
    chat = await chat_service.get_chat(user_id, req.chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="chat not found")

    chat.interrupted = True

    from storage.repository import chat as chat_repo
    await chat_repo.save_chat(user_id, chat)
    # Stop revokes MCP launch grants now, not when the monitor notices the
    # exit; a process that outlives the stop cannot reach connectors.
    try:
        from storage.service.mcp import end_chat_launches
        await asyncio.to_thread(end_chat_launches, _get_user_id(request), req.chat_id)
    except Exception as exc:
        logger.warning("stop: MCP launch revocation failed chat_id={}: {}", req.chat_id, type(exc).__name__)

    if getattr(chat, "backend", None) in _INLINE_STOP_BACKENDS:
        return {"ok": True, "teardown": "not_applicable"}

    teardown = "unknown"
    try:
        from agent.chat_target import build_stop_teardown, close_owned_client, layout, open_owned_client

        # A disabled node still tears down: this chat already lives there.
        node = layout(_get_user_id(request), getattr(chat, "execution_target", None), allow_disabled=True)
        spec = build_stop_teardown(node, req.chat_id)
        if spec.transport == "vm":
            from agent.vm_command import execute_vm_command
            output = await execute_vm_command(
                node.anchor,
                ["sh", "-c", spec.command],
                timeout=20,
                wake=False,
            )
        else:
            client = await asyncio.to_thread(open_owned_client, node)
            try:
                from agent.claude_code import _ssh_exec
                output = await asyncio.to_thread(_ssh_exec, client, spec.command)
            finally:
                await asyncio.to_thread(close_owned_client, client)
        last = ""
        if isinstance(output, str) and output.splitlines():
            last = output.splitlines()[-1]
        if last == "gone":
            teardown = "confirmed"
        elif last == "alive":
            teardown = "pending"
        else:
            logger.warning(
                "stop teardown unparseable chat_id={} last_line={!r}",
                req.chat_id, last,
            )
    except Exception as exc:
        logger.warning(
            "stop teardown failed chat_id={}: {}",
            req.chat_id, type(exc).__name__,
        )
    return {"ok": True, "teardown": teardown}


class AttentionRequest(BaseModel):
    chat_id: str
    clear: Optional[bool] = False


@router.post("/attention")
async def post_chat_attention(req: AttentionRequest, request: Request):
    """Explicit blocked-on-Roy signal (`y chat attention`), owner-scoped like every
    other per-chat mutation. A missing chat_id or a chat owned by another user
    both 404 identically because the lookup itself is scoped to the
    authenticated owner (no separate cross-owner check needed)."""
    user_id = _get_user_id(request)
    chat = await chat_service.get_chat(user_id, req.chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="chat not found")

    if req.clear:
        await asyncio.to_thread(chat_service.clear_chat_needs_attention, user_id, req.chat_id)
    else:
        await asyncio.to_thread(chat_service.mark_chat_needs_attention, user_id, req.chat_id)

    return {"ok": True, "needs_attention": not req.clear}


@router.get("/share")
async def get_share_chat(share_id: str = Query(...), password: Optional[str] = Query(None)):
    from storage.service.user import get_default_user_id
    from storage.repository import chat as chat_repo
    from storage import share_password as sp

    default_user_id = await asyncio.to_thread(get_default_user_id)
    chat = await chat_service.get_chat(default_user_id, share_id)
    if chat is None or not chat.origin_chat_id:
        raise HTTPException(status_code=404, detail="shared chat not found")

    password_hash = await asyncio.to_thread(
        chat_repo.get_share_password_hash, default_user_id, share_id,
    )
    if password_hash:
        if not password:
            raise HTTPException(status_code=401, detail={"password_required": True})
        allowed, retry_after = await asyncio.to_thread(sp.check_rate_limit, share_id)
        if not allowed:
            raise HTTPException(status_code=429, detail={"retry_after": retry_after})
        if not await asyncio.to_thread(sp.verify_password, password, password_hash):
            await asyncio.to_thread(sp.record_failure, share_id)
            raise HTTPException(status_code=403, detail="Invalid password")

    return {
        "chat_id": chat.id,
        "messages": [m.to_dict() for m in chat.messages],
        "create_time": chat.create_time,
        "origin_chat_id": chat.origin_chat_id,
        "origin_message_id": chat.origin_message_id,
    }


def _current_provider_route(user_id: int, chat: Chat, configs=None) -> Optional[str]:
    """The provider route this chat runs on now, or None when its bot has none.

    `chat.provider_route` stores the chat's provider pin: a creation-time pin
    (todo 4912) or a failover/quota pin (todos 4727 / 4893). A chat without a
    pin uses its deterministic chat-id hash. The detail surface shows one
    value, the pin when present and the hashed route otherwise. Bots without
    routes keep their payload unchanged.
    """
    if not chat.bot_name:
        return None
    if configs is not None:
        config = next((cfg for cfg in configs if cfg.name == chat.bot_name), None)
    else:
        config = bot_service.get_config(user_id, chat.bot_name)
    from storage.service.llm_routing import chat_provider_route

    return chat_provider_route(config, chat.id, chat.provider_route, chat.backend)


_DETAIL_ACTIVITY_UNSET = object()


def _detail_needs_gate_configs(chat: Chat) -> bool:
    gate = chat_service.resume_gate
    return (
        not chat.running
        and not gate.is_imported_archive(chat)
        and chat.backend in gate.AGENTIC_BACKENDS
        and bool(chat.external_id)
    )


def _load_detail_configs(user_id: int, chat: Chat) -> list:
    """Only the bot configs this chat's detail actually reads (todo 5216).

    Entry chats without a bot_name skip config reads entirely. A named bot
    needs only its own projected row; an unnamed agentic chat reads projected
    owner rows only when the resume gate can apply.
    """
    if not chat.bot_name:
        if _detail_needs_gate_configs(chat):
            return bot_service.list_configs_projected(user_id)
        return []
    config = bot_service.get_config_projected(user_id, chat.bot_name)
    return [config] if config is not None else []


def _load_detail_activity(user_id: int, chat_id: str):
    from storage.service import chat_model_activity as activity_service

    return activity_service.latest_for_chat(user_id, chat_id)


def _build_chat_detail(user_id: int, chat: Chat, *, configs=None,
                       latest=_DETAIL_ACTIVITY_UNSET) -> dict:
    """The `/api/chat/detail` payload, shared by detail and snapshot (todo 5116).

    Configs are read on demand and projected (todo 5216); callers may pass
    fresh configs and latest activity prefetched in parallel with the row
    version check. Synchronous on purpose: callers run it in a worker thread.
    """
    if configs is None:
        configs = _load_detail_configs(user_id, chat)
    result = {
        "chat_id": chat.id,
    }
    refusal = (
        None if chat.running
        else chat_service.resume_gate.evaluate(user_id, chat, configs=configs)
    )
    if refusal:
        result["resume_gate"] = {"read_only": True, **refusal.detail()}
    if chat.work_dir:
        result["work_dir"] = chat.work_dir
    result["role"] = chat.role
    manager_identity = chat_service.effective_manager_identity(chat)
    if manager_identity:
        result["manager_identity"] = manager_identity
        manager_tag = chat_service.manager_identity_tag(manager_identity)
        if manager_tag:
            result["manager_tag"] = manager_tag
    if chat.topic:
        result["topic"] = chat.topic
    if chat.skill:
        result["skill"] = chat.skill
    if chat.trace_id:
        result["trace_id"] = chat.trace_id
    if chat.backend:
        result["backend"] = chat.backend
    if chat.origin:
        result["origin"] = chat.origin
    if chat.backend_version:
        result["backend_version"] = chat.backend_version
    if chat.backend_version_launched:
        result["backend_version_launched"] = chat.backend_version_launched
    if chat.bot_name:
        result["bot_name"] = chat.bot_name
    provider_route = _current_provider_route(user_id, chat, configs=configs)
    if provider_route:
        result["provider_route"] = provider_route
    if chat.tier:
        result["tier"] = chat.tier
    result.update(execution_target_detail(chat))
    if latest is _DETAIL_ACTIVITY_UNSET:
        latest = _load_detail_activity(user_id, chat.id)
    if latest is not None and latest.get("latest_observed_at") is not None:
        result["input_tokens"] = latest.get("latest_input_tokens")
        result["output_tokens"] = latest.get("latest_output_tokens")
        result["cache_read_input_tokens"] = latest.get("latest_cache_read_tokens")
        result["cache_creation_input_tokens"] = latest.get("latest_cache_write_tokens")
    elif chat.context_window is not None:
        result["input_tokens"] = chat.input_tokens
        result["output_tokens"] = chat.output_tokens
        result["cache_read_input_tokens"] = chat.cache_read_input_tokens
        result["cache_creation_input_tokens"] = chat.cache_creation_input_tokens
    if chat.context_window is not None:
        result["context_window"] = chat.context_window
    # Session spend. Absent on chats completed before cumulative usage was
    # recorded, and independent of the live context fields above.
    if chat.cumulative_input_tokens is not None:
        result["cumulative_input_tokens"] = chat.cumulative_input_tokens
        result["cumulative_output_tokens"] = chat.cumulative_output_tokens
        result["cumulative_cache_read_input_tokens"] = chat.cumulative_cache_read_input_tokens
        result["cumulative_cache_creation_input_tokens"] = chat.cumulative_cache_creation_input_tokens
    return result


@router.get("/exists")
async def get_chat_exists(chat_id: str = Query(""), request: Request = None):
    """Owner-scoped chat-id existence check (todo 4981)."""
    user_id = _get_user_id(request)
    return {"exists": await chat_service.chat_exists(user_id, chat_id)}


@router.get("/detail")
async def get_chat_detail(chat_id: str = Query(...), request: Request = None):
    user_id = _get_user_id(request)
    chat = await chat_service.get_chat(user_id, chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="chat not found")
    return await asyncio.to_thread(_build_chat_detail, user_id, chat)


# First snapshot a process serves is flagged in Server-Timing (cold container).
_snapshot_served = False
_snapshot_cache = ChatSnapshotCache()


def _extract_reference_keys(payload: List[dict]) -> List[str]:
    reference_keys = []
    seen_reference_keys = set()
    for data in payload:
        if data.get("role") not in ("user", "assistant"):
            continue
        content = data.get("content")
        if isinstance(content, str):
            texts = [content]
        elif isinstance(content, list):
            texts = [
                part.get("text")
                for part in content
                if isinstance(part, dict) and isinstance(part.get("text"), str)
            ]
        else:
            texts = []
        for text in texts:
            for key in reference_service.extract_message_references(text):
                if key not in seen_reference_keys:
                    seen_reference_keys.add(key)
                    reference_keys.append(key)
                if len(reference_keys) >= reference_service.MAX_REFERENCE_CANDIDATES:
                    break
            if len(reference_keys) >= reference_service.MAX_REFERENCE_CANDIDATES:
                break
        if len(reference_keys) >= reference_service.MAX_REFERENCE_CANDIDATES:
            break
    return reference_keys


def _resolve_snapshot_references(user_id: int, reference_keys: List[str]) -> dict:
    db_pairs = []
    for key in reference_keys:
        entity_type, _, ident = key.partition(":")
        if entity_type in reference_service.HOST_REFERENCE_TYPES:
            db_pairs.append((entity_type, ident))
    resolved = (
        reference_service.resolve_references(
            user_id,
            db_pairs,
            include_files=False,
            include_modules=False,
        )
        if db_pairs
        else {}
    )
    references = {}
    for entity_type, ident in db_pairs:
        key = f"{entity_type}:{ident}"
        found = bool(resolved.get(key, False))
        if (
            not found
            and entity_type == "note"
            and reference_service.is_note_path_candidate(ident)
        ):
            # Note path candidates may exist on the owner's node; leave them
            # for the client's batched existence check.
            continue
        references[key] = found
    return references


def _render_snapshot_messages(chat: Chat, limit, extract_references: bool):
    payload = [msg.to_dict() for msg in chat.messages]
    payload = apply_tool_content_limit(payload, limit)
    messages = [{"index": idx, "type": "message", "data": data} for idx, data in enumerate(payload)]
    messages_bytes = json.dumps(
        messages, ensure_ascii=False, allow_nan=False, separators=(",", ":"),
    ).encode("utf-8")
    reference_keys = _extract_reference_keys(payload) if extract_references else None
    return messages_bytes, reference_keys


def _snapshot_chat_meta(chat: Chat) -> Chat:
    """The cached Chat metadata: user message id/timestamp stubs only.

    The resume gate's legacy stored-row fallback reads the user-message floor
    (id and unix timestamp), and nothing else in detail reads messages.
    """
    stubs = [
        Message(role="user", content="", timestamp="", unix_timestamp=msg.unix_timestamp, id=msg.id)
        for msg in chat.messages if msg.role == "user"
    ]
    return replace(chat, messages=stubs)


def _reference_keys_from_cached_messages(messages_bytes: bytes) -> List[str]:
    items = json.loads(messages_bytes)
    payload = [item["data"] for item in items if isinstance(item, dict) and isinstance(item.get("data"), dict)]
    return _extract_reference_keys(payload)


def _accepts_gzip(request) -> bool:
    headers = getattr(request, "headers", None)
    if headers is None:
        return False
    accept_encoding = headers.get("accept-encoding", "")
    for part in accept_encoding.split(","):
        token, _, params = part.strip().partition(";")
        if token.strip().lower() not in ("gzip", "*"):
            continue
        quality = 1.0
        for param in params.split(";"):
            name, sep, value = param.strip().partition("=")
            if sep and name.strip().lower() == "q":
                try:
                    quality = float(value.strip())
                except ValueError:
                    quality = 0.0
        if quality > 0:
            return True
    return False


def _snapshot_body(messages_bytes: bytes, references: dict, running: bool,
                   interrupted: bool, detail: dict) -> bytes:
    tail = json.dumps(
        {
            "references": references,
            "running": running,
            "interrupted": interrupted,
            "detail": detail,
        },
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return b'{"messages":' + messages_bytes + b"," + tail[1:]


@router.get("/messages/snapshot")
async def get_chat_messages_snapshot(
    chat_id: str = Query(...),
    request: Request = None,
    tool_content_limit: Optional[int] = Query(None, ge=TOOL_CONTENT_LIMIT_MIN, le=TOOL_CONTENT_LIMIT_MAX),
    include_references: bool = Query(True),
):
    global _snapshot_served
    t_start = time.perf_counter()
    cold = not _snapshot_served
    _snapshot_served = True
    user_id = _get_user_id(request)
    key = (user_id, chat_id, tool_content_limit)
    cached = _snapshot_cache.peek(key)
    prefetched = None
    if cached is not None:
        # Hot path: validate the cached version while reading the fresh
        # detail inputs (at most two extra connections; todo 5216).
        version, configs, latest = await asyncio.gather(
            chat_service.get_chat_row_version(user_id, chat_id),
            asyncio.to_thread(_load_detail_configs, user_id, cached.chat),
            asyncio.to_thread(_load_detail_activity, user_id, cached.chat.id),
        )
        if version is None:
            _snapshot_cache.invalidate_chat(user_id, chat_id)
            raise HTTPException(status_code=404, detail="chat not found")
        entry = _snapshot_cache.get(key, version)
        if entry is not None:
            prefetched = (entry, configs, latest)
    else:
        version = await chat_service.get_chat_row_version(user_id, chat_id)
        if version is None:
            _snapshot_cache.invalidate_chat(user_id, chat_id)
            raise HTTPException(status_code=404, detail="chat not found")

    if prefetched is not None:
        entry, configs, latest = prefetched
        messages_bytes = entry.messages_bytes
        reference_keys = entry.reference_keys
        detail_chat = entry.chat
        t_db = time.perf_counter()
        detail = await asyncio.to_thread(
            _build_chat_detail, user_id, detail_chat, configs=configs, latest=latest,
        )
    else:
        entry = _snapshot_cache.get(key, version)
        if entry is None:
            chat = await chat_service.get_chat(user_id, chat_id)
            if chat is None:
                _snapshot_cache.invalidate_chat(user_id, chat_id)
                raise HTTPException(status_code=404, detail="chat not found")
            messages_bytes, reference_keys = await asyncio.to_thread(
                _render_snapshot_messages, chat, tool_content_limit, include_references,
            )
            detail_chat = _snapshot_chat_meta(chat)
            _snapshot_cache.put(
                key, version, messages_bytes, reference_keys, detail_chat,
            )
        else:
            messages_bytes = entry.messages_bytes
            reference_keys = entry.reference_keys
            detail_chat = entry.chat
        t_db = time.perf_counter()
        detail = await asyncio.to_thread(_build_chat_detail, user_id, detail_chat)
    if include_references:
        if reference_keys is None:
            reference_keys = await asyncio.to_thread(
                _reference_keys_from_cached_messages, messages_bytes,
            )
            _snapshot_cache.set_reference_keys(key, reference_keys)
        references = await asyncio.to_thread(
            _resolve_snapshot_references, user_id, list(reference_keys),
        )
    else:
        references = {}
    body = _snapshot_body(
        messages_bytes, references, detail_chat.running, detail_chat.interrupted, detail,
    )
    # Precompress at the origin so Cloudflare can pass through a sized body
    # instead of re-encoding to chunked (todo 5216).
    compressed = _accepts_gzip(request)
    if compressed:
        body = gzip.compress(body, compresslevel=4)
    # Same bytes as FastAPI's default JSONResponse, minus jsonable_encoder.
    response = Response(content=body, media_type="application/json")
    response.headers.add_vary_header("Accept-Encoding")
    if compressed:
        response.headers["Content-Encoding"] = "gzip"
    t_end = time.perf_counter()
    timing = (
        f"db;dur={(t_db - t_start) * 1000:.1f}, "
        f"build;dur={(t_end - t_db) * 1000:.1f}, "
        f"app;dur={(t_end - t_start) * 1000:.1f}"
    )
    if cold:
        timing += ', cold;desc="first"'
    response.headers["Server-Timing"] = timing
    return response


@router.get("/messages/content")
async def get_chat_message_content(
    chat_id: str = Query(...),
    tool_call_id: str = Query(...),
    request: Request = None,
):
    user_id = _get_user_id(request)
    chat = await chat_service.get_chat(user_id, chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="chat not found")

    matches = [
        msg for msg in chat.messages
        if msg.role == "tool" and msg.tool_call_id == tool_call_id
    ]
    if not matches:
        raise HTTPException(status_code=404, detail="tool result not found")
    if len(matches) > 1:
        raise HTTPException(status_code=409, detail="duplicate tool_call_id")

    msg = matches[0]
    content = msg.content if isinstance(msg.content, str) else ""
    return {
        "chat_id": chat.id,
        "tool_call_id": tool_call_id,
        "role": msg.role,
        "content": content,
        "content_length": len(content) if isinstance(msg.content, str) else 0,
    }


@router.get("/messages")
async def get_chat_messages(
    request: Request,
    chat_id: str = Query(...),
    last_index: int = Query(0, ge=0),
    tool_content_limit: Optional[int] = Query(None, ge=TOOL_CONTENT_LIMIT_MIN, le=TOOL_CONTENT_LIMIT_MAX),
):
    user_id = _get_user_id(request)
    chat = await chat_service.get_chat(user_id, chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="chat not found")
    limit = tool_content_limit

    async def event_stream():
        idx = last_index
        while True:
            chat = await chat_service.get_chat(user_id, chat_id)
            if chat is None:
                yield {"event": "error", "data": json.dumps({"error": "chat not found"})}
                return

            messages = chat.messages
            dupes = duplicate_tool_call_ids(messages) if limit is not None else set()
            call_args = assistant_tool_call_arguments(messages) if limit is not None else {}
            while idx < len(messages):
                msg = messages[idx]
                msg_data = truncate_tool_content(msg.to_dict(), limit, dupes)
                if limit is not None:
                    msg_data = drop_duplicate_tool_arguments(msg_data, call_args, dupes)
                idx_val = idx
                idx += 1
                yield {
                    "event": "message",
                    "data": json.dumps({"index": idx_val, "type": "message", "data": msg_data}),
                }

            # Check if chat was interrupted
            if chat.interrupted:
                yield {"event": "done", "data": json.dumps({"status": "interrupted"})}
                return

            # Check if chat is done (last message is assistant with no tool_calls and not running)
            last_msg = messages[-1] if messages else None
            if not chat.running and (
                chat.role == ENTRY_ROLE
                or (last_msg and last_msg.role == "assistant" and not last_msg.tool_calls)
            ):
                yield {"event": "done", "data": json.dumps({"status": "completed"})}
                return

            await asyncio.sleep(1)

    return EventSourceResponse(event_stream())


class CreateChatWakeupRequest(BaseModel):
    chat_id: str
    message: str
    due_at: str
    trace_id: Optional[str] = None
    from_chat_id: Optional[str] = None
    from_topic: Optional[str] = None  # deprecated input alias
    from_role: Optional[str] = None

    @field_validator("from_role")
    @classmethod
    def check_from_role(cls, value):
        return validate_role(value)

    @model_validator(mode="after")
    def map_legacy_from_topic(self):
        if "from_role" not in self.model_fields_set:
            self.from_role = legacy_topic_to_role(self.from_topic)
        return self


class CancelChatWakeupRequest(BaseModel):
    wakeup_id: str


@router.post("/wakeup")
async def post_create_chat_wakeup(req: CreateChatWakeupRequest, request: Request):
    """Register a durable server-side wakeup (todo 3655): delivered into the
    target chat as an ordinary dispatch at due_at, and treated as
    trace-liveness watchdog evidence until then."""
    user_id = _get_user_id(request)
    _reject_pasted_trace_prefix(req.message)
    try:
        wakeup = await wakeup_service.create_wakeup(
            user_id, req.chat_id, req.message, req.due_at,
            trace_id=req.trace_id, from_chat_id=req.from_chat_id, from_role=req.from_role,
            from_topic=req.from_topic,
        )
    except ChatWakeupInvalid as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return wakeup.to_dict()


@router.get("/wakeup")
def get_list_chat_wakeups(
    request: Request,
    trace_id: Optional[str] = Query(None),
    show_all: bool = Query(False, alias="all"),
    limit: int = Query(50),
):
    user_id = _get_user_id(request)
    wakeups = wakeup_service.list_wakeups(user_id, trace_id=trace_id, all_statuses=show_all, limit=limit)
    return [w.to_dict() for w in wakeups]


@router.post("/wakeup/cancel")
def post_cancel_chat_wakeup(req: CancelChatWakeupRequest, request: Request):
    user_id = _get_user_id(request)
    existing = wakeup_service.get_wakeup(user_id, req.wakeup_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="wakeup not found")
    if existing.status != "pending":
        raise HTTPException(
            status_code=409,
            detail=f"wakeup is '{existing.status}', only a pending wakeup can be cancelled",
        )
    cancelled = wakeup_service.cancel_wakeup(user_id, req.wakeup_id)
    if cancelled is None:
        raise HTTPException(status_code=409, detail="wakeup is no longer pending")
    return cancelled.to_dict()


CODEX_IMPORT_THREAD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
CODEX_IMPORT_S3_PREFIX = "tmp/mac-codex-sync/threads/"
_CODEX_IMPORT_S3_CLIENT = None


class ImportCodexChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    thread_id: str
    updated_at_ms: StrictInt
    s3_key: str
    todo_id: Optional[str] = None
    title: Optional[str] = None


def _codex_import_s3_client():
    global _CODEX_IMPORT_S3_CLIENT
    if _CODEX_IMPORT_S3_CLIENT is None:
        import boto3

        _CODEX_IMPORT_S3_CLIENT = boto3.client("s3")
    return _CODEX_IMPORT_S3_CLIENT


def _validate_codex_import_request(req: ImportCodexChatRequest) -> None:
    if not CODEX_IMPORT_THREAD_RE.fullmatch(req.thread_id):
        raise HTTPException(status_code=400, detail="thread_id is invalid")
    if req.updated_at_ms < 0:
        raise HTTPException(status_code=400, detail="updated_at_ms must be non-negative")
    prefix = f"{CODEX_IMPORT_S3_PREFIX}{req.thread_id}/"
    if not req.s3_key.startswith(prefix):
        raise HTTPException(status_code=400, detail=f"s3_key must start with {prefix}")
    suffix = req.s3_key[len(prefix):]
    if "\\" in suffix or any(part in {"", ".", ".."} for part in suffix.split("/")):
        raise HTTPException(status_code=400, detail="s3_key has an invalid path segment")


def _import_codex_chat_sync(user_id: int, req: ImportCodexChatRequest) -> dict:
    from agent.codex_desktop import convert_codex_desktop_export
    from agent.codex_desktop_import import (
        parse_export_bytes,
        resolve_title,
        resolve_todo,
        upsert_archive,
    )

    _validate_codex_import_request(req)
    bucket = os.environ.get("Y_AGENT_S3_BUCKET", "")
    if not bucket:
        raise HTTPException(status_code=503, detail="Y_AGENT_S3_BUCKET is not configured")

    from botocore.exceptions import ClientError

    try:
        obj = _codex_import_s3_client().get_object(Bucket=bucket, Key=req.s3_key)
        raw = obj["Body"].read()
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in {"NoSuchKey", "404", "NotFound"}:
            raise HTTPException(status_code=404, detail="Codex export object not found") from exc
        logger.warning("codex import S3 read failed key={} code={}", req.s3_key, code)
        raise HTTPException(status_code=503, detail="Codex export is temporarily unavailable") from exc

    try:
        payload = parse_export_bytes(raw, req.s3_key)
        archive = convert_codex_desktop_export(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if archive.thread_id != req.thread_id:
        raise HTTPException(
            status_code=400,
            detail="export thread_id does not match request thread_id",
        )

    explicit_title = bool((req.title or "").strip())
    title = resolve_title(archive, req.title)
    resolved_todo, matched_by = resolve_todo(user_id, archive, req.todo_id, require_todo=True)
    result = {"status": "no_match"}
    if resolved_todo:
        chat_id, created, _linked = upsert_archive(
            user_id, archive, title, resolved_todo, matched_by,
            explicit_title=explicit_title,
        )
        result = {
            "status": "imported" if created else "updated",
            "chat_id": chat_id,
            "todo_id": resolved_todo,
            "matched_by": matched_by,
        }

    try:
        _codex_import_s3_client().delete_object(Bucket=bucket, Key=req.s3_key)
    except ClientError as exc:
        logger.warning("codex import S3 cleanup failed key={}: {}", req.s3_key, exc)
    logger.info(
        "codex chat import user_id={} thread_id={} updated_at_ms={} status={}",
        user_id, req.thread_id, req.updated_at_ms, result["status"],
    )
    return result


@router.post("/import-codex")
async def post_import_codex_chat(req: ImportCodexChatRequest, request: Request):
    """Import one Codex Desktop thread export from S3 as a read-only chat (todo 4988)."""
    return await asyncio.to_thread(_import_codex_chat_sync, _get_user_id(request), req)
