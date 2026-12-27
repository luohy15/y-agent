"""Note path guards shared by the control-plane relay and direct-DB nodes.

The relay owns these database reads/writes for tenant nodes (no DB); a
developer node in direct database mode may use the same helpers when it is
reached without a signed context. All functions import the database-backed
note service lazily so a tenant node never loads it on the signed path.
"""

from __future__ import annotations

import json
import os
from typing import Optional

_NOTE_CLEANUP_PAGE_SIZE = 10000


def _workspace_home() -> str:
    raw = (os.environ.get("Y_AGENT_HOME") or "").strip() or "/Users/roy/luohy15"
    return os.path.normpath(raw)


def _expand_home(path: str, home: str) -> Optional[str]:
    if not path.startswith("~"):
        return path
    if path == "~":
        return home
    if path.startswith("~/"):
        return os.path.join(home, path[2:])
    return None


def content_key_from_body(body: bytes, work_dir: Optional[str] = None) -> Optional[str]:
    """Return the workspace-relative content key for a rename/delete body.

    ``work_dir`` comes from the request query, matching the node route
    signature and the web client's ``buildActionUrl``/``buildRenameUrl``; the
    body carries only ``path`` (plus ``new_name`` for rename). The lexical
    resolution follows node ``resolve_operand`` against Y_AGENT_HOME: ``~``
    expands to the workspace home, relative paths resolve under ``work_dir``
    (or the home when absent), absolute paths stay absolute, and anything
    outside the home yields no key so the node rejects the request itself.

    Boundary: the relay does not have the node filesystem, so a symlinked
    parent directory inside the workspace resolves lexically here while the
    node applies ``realpath``; ordinary workspace paths and the home symlink
    root produce the same relative key.
    """
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    path = data.get("path")
    if not isinstance(path, str) or not path or "\0" in path:
        return None
    if work_dir is not None and (not isinstance(work_dir, str) or "\0" in work_dir):
        return None
    home = _workspace_home()
    base = home
    if work_dir:
        expanded = _expand_home(work_dir, home)
        if expanded is None:
            return None
        base = os.path.normpath(expanded if os.path.isabs(expanded) else os.path.join(home, expanded))
        try:
            if os.path.commonpath([base, home]) != home:
                return None
        except ValueError:
            return None
    expanded_path = _expand_home(path, home)
    if expanded_path is None:
        return None
    candidate = os.path.normpath(
        expanded_path if os.path.isabs(expanded_path) else os.path.join(base, expanded_path)
    )
    try:
        if os.path.commonpath([candidate, home]) != home:
            return None
    except ValueError:
        return None
    return os.path.relpath(candidate, home)


def list_notes_at_path(user_id: int, content_key: str):
    from storage.service import note as note_service

    return note_service.list_notes_at_path(user_id, content_key)


def rename_blocked_detail(notes) -> str:
    keys = [note.content_key for note in notes[:5]]
    remainder = len(notes) - len(keys)
    listed = ", ".join(keys) + (f", and {remainder} more" if remainder > 0 else "")
    return f"Cannot rename: notes still point at this path via content_key: {listed}"


def _exact_live_note_ids(user_id: int, content_key: str) -> list[str]:
    from storage.service import note as note_service

    ids: list[str] = []
    offset = 0
    while True:
        page = note_service.list_notes(
            user_id,
            limit=_NOTE_CLEANUP_PAGE_SIZE,
            offset=offset,
            include_deleted=False,
        )
        for note in page:
            if note.content_key != content_key or note.deleted_at:
                continue
            if isinstance(note.note_id, str) and note.note_id:
                ids.append(note.note_id)
        if len(page) < _NOTE_CLEANUP_PAGE_SIZE:
            return ids
        offset += _NOTE_CLEANUP_PAGE_SIZE


def cleanup_notes_after_delete(user_id: int, content_key: str) -> None:
    """Soft-delete exact-match live note rows after the file is gone."""
    from loguru import logger
    from storage.service import note as note_service

    try:
        blockers = note_service.list_notes_at_path(user_id, content_key)
        if not any(note.content_key == content_key for note in blockers):
            return
        for note_id in _exact_live_note_ids(user_id, content_key):
            result = note_service.delete_note(user_id, note_id, force=True)
            if not result or not result.get("ok"):
                logger.warning(
                    "note cleanup after deleting {} was refused for note {}: {}",
                    content_key,
                    note_id,
                    result,
                )
    except Exception:
        logger.exception("note cleanup after deleting {} failed", content_key)
