"""Shared Codex Desktop export import core (todo 4988).

Used by `y chat import-codex` and `POST /api/chat/import-codex`: load a gzip
JSON export, resolve the todo to link, and upsert the read-only archive chat
plus its chat-todo link.
"""

from __future__ import annotations

import gzip
import io
import json
import zlib
from typing import Optional, Tuple

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from agent.codex_desktop import (
    CODEX_DESKTOP_BACKEND,
    CODEX_DESKTOP_ORIGIN,
    MAC_EXECUTION_TARGET,
    CodexDesktopArchive,
    prompt_todo_ids,
    todo_id_from_cwd,
)
from storage.database.base import get_db
from storage.dto.chat import Chat
from storage.repository import chat_todo_link as link_repo
from storage.repository.chat import _extract_search_text, _extract_title
from storage.service import todo as todo_service
from storage.service.chat import CHAT_ID_CREATE_ATTEMPTS, new_chat_id
from storage.util import get_unix_timestamp, get_utc_iso8601_timestamp

__all__ = [
    "ExportLoadError",
    "MAX_EXPORT_COMPRESSED_BYTES",
    "MAX_EXPORT_DECOMPRESSED_BYTES",
    "TodoNotFoundError",
    "load_export",
    "parse_export_bytes",
    "read_export_stream",
    "resolve_title",
    "resolve_todo",
    "upsert_archive",
]


# Bounds on an inbound Codex Desktop export so one import cannot hold an
# unbounded compressed or decompressed buffer in the API process (todo 5232).
MAX_EXPORT_COMPRESSED_BYTES = 20 * 1024 * 1024
MAX_EXPORT_DECOMPRESSED_BYTES = 100 * 1024 * 1024
_READ_CHUNK_BYTES = 1024 * 1024


class ExportLoadError(ValueError):
    """The export could not be read or is not a gzip JSON object."""


class TodoNotFoundError(ValueError):
    """The explicitly requested todo does not exist or was deleted."""


def read_export_stream(stream, source: str = "export") -> bytes:
    """Read a compressed export stream with a bounded total size."""
    chunks = []
    total = 0
    while True:
        chunk = stream.read(_READ_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_EXPORT_COMPRESSED_BYTES:
            raise ExportLoadError(
                f"Export {source} exceeds the {MAX_EXPORT_COMPRESSED_BYTES} byte compressed limit"
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _decompress_limited(raw: bytes, source: str) -> bytes:
    chunks = []
    total = 0
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
            while True:
                chunk = stream.read(_READ_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_EXPORT_DECOMPRESSED_BYTES:
                    raise ExportLoadError(
                        f"Export {source} exceeds the {MAX_EXPORT_DECOMPRESSED_BYTES} byte decompressed limit"
                    )
                chunks.append(chunk)
    except ExportLoadError:
        raise
    except (OSError, ValueError, EOFError, zlib.error) as exc:
        raise ExportLoadError(f"Failed to read export {source}: {exc}") from exc
    return b"".join(chunks)


def parse_export_bytes(raw: bytes, source: str = "export") -> dict:
    if len(raw) > MAX_EXPORT_COMPRESSED_BYTES:
        raise ExportLoadError(
            f"Export {source} exceeds the {MAX_EXPORT_COMPRESSED_BYTES} byte compressed limit"
        )
    try:
        payload = json.loads(_decompress_limited(raw, source).decode("utf-8"))
    except ExportLoadError:
        raise
    except (OSError, ValueError, EOFError, zlib.error) as exc:
        raise ExportLoadError(f"Failed to read export {source}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ExportLoadError("Export root must be a JSON object")
    return payload


def load_export(path: str) -> dict:
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except OSError as exc:
        raise ExportLoadError(f"Failed to read export {path}: {exc}") from exc
    return parse_export_bytes(raw, path)


def resolve_title(archive: CodexDesktopArchive, title: Optional[str] = None) -> str:
    return (title or "").strip() or archive.title or _extract_title(archive.chat) or archive.thread_id


def _existing_todo(user_id: int, token: str):
    todo = todo_service.get_todo(user_id, token)
    if todo is None or todo.status == "deleted":
        return None
    return todo


def resolve_todo(
    user_id: int,
    archive: CodexDesktopArchive,
    explicit_todo: Optional[str] = None,
    *,
    require_todo: bool = False,
) -> Tuple[Optional[str], Optional[str]]:
    """Match order: explicit --todo > cwd > prompt path; todo must exist (incl. completed)."""
    if explicit_todo:
        todo = _existing_todo(user_id, explicit_todo)
        if todo is None:
            if require_todo:
                return None, None
            raise TodoNotFoundError(f"Todo not found: {explicit_todo}")
        return todo.todo_id, "manual"
    cwd_match = todo_id_from_cwd(archive.work_dir)
    if cwd_match:
        candidate, matched_by = cwd_match
        todo = _existing_todo(user_id, candidate)
        if todo is not None:
            return todo.todo_id, matched_by
    texts = [
        message.content
        for message in archive.chat.messages
        if message.role == "user" and isinstance(message.content, str)
    ]
    for candidate in prompt_todo_ids(texts):
        todo = _existing_todo(user_id, candidate)
        if todo is not None:
            return todo.todo_id, "prompt_path"
    return None, None


def _params(user_id: int, chat: Chat, title: str, archive, updated_unix: int) -> dict:
    return {
        "uid": user_id,
        "cid": chat.id,
        "title": title,
        "eid": archive.thread_id,
        "backend": CODEX_DESKTOP_BACKEND,
        "origin": CODEX_DESKTOP_ORIGIN,
        "et": MAC_EXECUTION_TARGET,
        "jc": json.dumps(chat.to_dict()),
        "st": _extract_search_text(chat),
        "ca": archive.chat.create_time,
        "cau": archive.created_at_ms,
        "ua": chat.update_time,
        "uau": updated_unix,
    }


def _insert_chat(session, params: dict) -> None:
    session.execute(
        text(
            "INSERT INTO chat (user_id, chat_id, title, external_id, backend, origin,"
            " execution_target, json_content, search_text, created_at, updated_at,"
            " created_at_unix, updated_at_unix)"
            " VALUES (:uid, :cid, :title, :eid, :backend, :origin, :et, :jc, :st,"
            " :ca, :ua, :cau, :uau)"
        ),
        params,
    )


def _update_chat(session, params: dict) -> None:
    session.execute(
        text(
            "UPDATE chat SET title = :title, external_id = :eid, backend = :backend,"
            " origin = :origin, execution_target = :et, json_content = :jc,"
            " search_text = :st, updated_at = :ua, updated_at_unix = :uau"
            " WHERE user_id = :uid AND chat_id = :cid"
        ),
        params,
    )


def upsert_archive(
    user_id: int,
    archive: CodexDesktopArchive,
    title: str,
    todo_id: Optional[str],
    matched_by: Optional[str],
    *,
    explicit_title: bool = False,
) -> Tuple[str, bool, bool]:
    """Insert or update the archive chat and link it once. Returns (chat_id, created, linked).

    Updates keep an existing non-empty title unless `explicit_title` overrides it.
    """
    chat = archive.chat
    chat.update_time = get_utc_iso8601_timestamp()
    updated_unix = get_unix_timestamp()

    with get_db() as session:
        existing_row = session.execute(
            text(
                "SELECT chat_id, title FROM chat WHERE user_id = :uid AND origin = :origin"
                " AND external_id = :eid ORDER BY id ASC LIMIT 1"
            ),
            {"uid": user_id, "origin": CODEX_DESKTOP_ORIGIN, "eid": archive.thread_id},
        ).one_or_none()
        if existing_row:
            existing, existing_title = existing_row
            chat.id = existing
            if not explicit_title and existing_title:
                title = existing_title
            _update_chat(session, _params(user_id, chat, title, archive, updated_unix))
            chat_id, created = existing, False
        else:
            last_exc = None
            chat_id = None
            for _ in range(CHAT_ID_CREATE_ATTEMPTS):
                chat.id = new_chat_id(user_id)
                params = _params(user_id, chat, title, archive, updated_unix)
                try:
                    with session.begin_nested():
                        _insert_chat(session, params)
                    last_exc = None
                    chat_id = chat.id
                    break
                except IntegrityError as exc:
                    last_exc = exc
            if last_exc is not None or chat_id is None:
                raise RuntimeError(
                    f"Failed to import chat with a unique chat_id after {CHAT_ID_CREATE_ATTEMPTS} attempts"
                ) from last_exc
            created = True

        linked = False
        if todo_id:
            linked = link_repo.create(
                user_id, chat_id, todo_id, matched_by or "manual", session=session,
            )
        return chat_id, created, linked

