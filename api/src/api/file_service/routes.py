"""EC2-local file service routes (todo 5087).

Serves the same 17 routes as y-module ``file/api.py`` under
``/api/module/file/*``, executing against the local filesystem instead of
running commands on a VM through Lambda/SSH. Response shapes and status codes
follow the module implementation, including the note rename guard and delete
cleanup, the 10MiB preview ceiling, and the 410 upload shim.
"""

from __future__ import annotations

import asyncio
import base64
import fnmatch
import json
import mimetypes
import os
import re
import stat
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from loguru import logger
from PIL import Image
from pydantic import BaseModel
from starlette.datastructures import UploadFile as StarletteUploadFile

from api.file_service.git_history import resolve_history_url
from api.file_service.paths import (
    denied_error,
    home_dir,
    is_within,
    outside_error,
    resolve_operand,
    resolve_read_path,
    resolve_work_dir,
    validate_photo_owner,
)
from storage.service import note as note_service
from storage.service import photo_store
from api.util.upload_transfer import handle_upload_request

router = APIRouter(prefix="/api/module/file")
photo_router = APIRouter(prefix="/api/module/file/photo")
signed_upload_router = APIRouter(prefix="/api/module/file/upload")

_MAX_STAT_BATCH_PATHS = 500
_MAX_IMAGE_SIZE_BATCH_PATHS = 100
_EXIF_ORIENTATION_TAG = 0x0112
_MAX_READ_BYTES = 10 * 1024 * 1024  # 10 MB
_NOTE_CLEANUP_PAGE_SIZE = 10000
_SKILLS_SUBDIR = ".agents/skills"


def _require_default_node(request: Request) -> int:
    """Bind file routes to the caller's own default EC2 node (this instance)."""
    from storage.service import vm_config as vm_service

    user_id = request.state.user_id
    vm_name = request.query_params.get("vm_name")
    canonical = vm_service.normalize_node_name(vm_name)
    if canonical != vm_service.DEFAULT_NODE:
        raise HTTPException(
            status_code=409,
            detail=(
                "file service serves the default node only; "
                f"node {canonical!r} is not available here"
            ),
        )
    local_instance = os.environ.get("Y_AGENT_FILE_SERVICE_INSTANCE_ID", "").strip()
    if not local_instance:
        raise HTTPException(
            status_code=503,
            detail="File service instance id is not configured",
        )
    config = vm_service.get_config(user_id, canonical)
    if config is None or config.ec2_instance_id != local_instance:
        raise HTTPException(status_code=403, detail={"reason": "instance_mismatch"})
    return user_id


@contextmanager
def _segment(request: Request, name: str):
    """Record one timing segment (milliseconds) for X-File-Service-Timing."""
    started = time.perf_counter()
    try:
        yield
    finally:
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        segments = getattr(request.state, "timing_segments", None)
        if not isinstance(segments, dict):
            segments = {}
            request.state.timing_segments = segments
        segments[name] = segments.get(name, 0.0) + elapsed_ms


def _parse_vscode_excludes(raw: str, key: str) -> list[str]:
    try:
        settings = json.loads(raw)
        excludes = settings.get(key, {})
        return [str(pat).removeprefix("**/") for pat, enabled in excludes.items() if enabled is True]
    except Exception:
        return []


def _get_vscode_excludes(base_dir: str, key: str) -> list[str]:
    try:
        raw = Path(base_dir, ".vscode/settings.json").read_text(encoding="utf-8")
    except Exception:
        return []
    return _parse_vscode_excludes(raw, key)


@router.get("/list")
async def list_files(
    request: Request,
    path: str = Query("."),
    vm_name: str = Query(None),
    work_dir: str = Query(None),
    sort: str = Query(None),
    user_id: int = Depends(_require_default_node),
):
    base = resolve_work_dir(work_dir, read=True)
    target = resolve_read_path(path, work_dir)
    excludes = _get_vscode_excludes(base, "files.exclude")
    logger.info("list_files excludes: {}", excludes)
    with _segment(request, "fs"):
        try:
            target_stat = os.stat(target)
            if not stat.S_ISDIR(target_stat.st_mode):
                return {"path": path, "entries": []}
            names = sorted(entry.name for entry in os.scandir(target))
        except OSError:
            return {"path": path, "entries": []}
        if sort == "atime":
            entries = []
            for name in names:
                if any(fnmatch.fnmatch(name, pat) for pat in excludes):
                    continue
                try:
                    info = os.lstat(os.path.join(target, name))
                except OSError:
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
                entries.append({"name": name, "type": "file", "atime": int(info.st_atime)})
            entries.sort(key=lambda entry: (-entry["atime"], entry["name"]))
            return {"path": path, "entries": entries}
        entries = []
        for name in names:
            if any(c < " " or c == "\x7f" for c in name):
                continue
            if any(fnmatch.fnmatch(name, pat) for pat in excludes):
                continue
            is_dir = os.path.isdir(os.path.join(target, name))
            entries.append({"name": name, "type": "directory" if is_dir else "file"})
        return {"path": path, "entries": entries}


@router.get("/stat")
async def stat_path(
    request: Request,
    path: str = Query(...),
    vm_name: str = Query(None),
    work_dir: str = Query(None),
    user_id: int = Depends(_require_default_node),
):
    target = resolve_read_path(path, work_dir)
    with _segment(request, "fs"):
        try:
            mode = os.stat(target).st_mode
        except (FileNotFoundError, NotADirectoryError):
            raise HTTPException(status_code=404, detail={"reason": "missing"}) from None
        except PermissionError:
            raise HTTPException(status_code=403, detail={"reason": "denied"}) from None
        except OSError:
            raise HTTPException(status_code=500, detail="Unable to stat path") from None
    kind = "directory" if stat.S_ISDIR(mode) else "file" if stat.S_ISREG(mode) else "other"
    return {"path": path, "type": kind}


class StatBatchRequest(BaseModel):
    paths: list[str]


@router.post("/stat/batch")
async def stat_paths_batch(
    request: Request,
    body: StatBatchRequest,
    vm_name: str = Query(None),
    user_id: int = Depends(_require_default_node),
):
    paths: list[str] = []
    seen: set[str] = set()
    for path in body.paths:
        if not path or not path.startswith("/"):
            raise HTTPException(status_code=400, detail="Paths must be absolute")
        if path in seen:
            continue
        seen.add(path)
        paths.append(path)
    if len(paths) > _MAX_STAT_BATCH_PATHS:
        raise HTTPException(status_code=400, detail=f"Too many paths (max {_MAX_STAT_BATCH_PATHS})")
    if not paths:
        return {"results": {}}
    home = home_dir()
    results: dict[str, dict] = {}
    with _segment(request, "fs"):
        for requested in paths:
            target = os.path.realpath(os.path.expanduser(requested))
            if not is_within(target, home):
                results[requested] = {"status": "denied"}
                continue
            try:
                mode = os.stat(target).st_mode
            except PermissionError:
                results[requested] = {"status": "denied"}
                continue
            except (FileNotFoundError, NotADirectoryError, OSError):
                results[requested] = {"status": "missing"}
                continue
            kind = "directory" if stat.S_ISDIR(mode) else "file" if stat.S_ISREG(mode) else "other"
            results[requested] = {"status": "ok", "type": kind}
    return {"results": {path: results.get(path, {"status": "missing"}) for path in paths}}


def _read_limited_sync(target: str) -> tuple[bytes, int]:
    size = os.path.getsize(target)
    if size > _MAX_READ_BYTES:
        raise HTTPException(status_code=413, detail={"reason": "too_large", "size": size})
    with open(target, "rb") as fh:
        return fh.read(), size


@router.get("/read")
async def read_file(
    request: Request,
    path: str = Query(...),
    vm_name: str = Query(None),
    work_dir: str = Query(None),
    user_id: int = Depends(_require_default_node),
):
    target = resolve_read_path(path, work_dir)
    home = home_dir()
    with _segment(request, "fs"):
        try:
            data, size = await asyncio.to_thread(_read_limited_sync, target)
        except HTTPException:
            raise
        except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
            raise HTTPException(status_code=404, detail={"reason": "missing"}) from None
        except PermissionError:
            raise HTTPException(status_code=403, detail={"reason": "denied"}) from None
        try:
            content = data.decode("utf-8")
        except UnicodeDecodeError:
            raise HTTPException(status_code=415, detail={"reason": "binary", "size": size}) from None
    content_key = os.path.relpath(target, home) if is_within(target, home) else None
    return {"path": path, "content": content, "content_key": content_key}


@router.get("/prd")
async def list_prd(
    request: Request,
    vm_name: str = Query(None),
    user_id: int = Depends(_require_default_node),
):
    home = home_dir()
    code_dir = os.path.join(home, "code")
    entries = []
    with _segment(request, "fs"):
        if not os.path.isdir(code_dir):
            return {"entries": entries}
        for project_entry in os.scandir(code_dir):
            if not project_entry.is_dir():
                continue
            if not is_within(os.path.realpath(project_entry.path), home):
                continue
            prd_dir = os.path.join(project_entry.path, "docs", "prd")
            if not os.path.isdir(prd_dir):
                continue
            if not is_within(os.path.realpath(prd_dir), home):
                continue
            for file_entry in os.scandir(prd_dir):
                if not file_entry.name.endswith(".md"):
                    continue
                if not file_entry.is_file():
                    continue
                if not is_within(os.path.realpath(file_entry.path), home):
                    continue
                entries.append(
                    {
                        "project": project_entry.name,
                        "name": file_entry.name,
                        "path": file_entry.path,
                    }
                )
    entries.sort(key=lambda entry: (entry["project"], entry["name"] != "README.md", entry["name"]))
    return {"entries": entries}


@router.get("/skills")
async def list_skills(
    request: Request,
    vm_name: str = Query(None),
    user_id: int = Depends(_require_default_node),
):
    home = home_dir()
    skills_dir = os.path.join(home, _SKILLS_SUBDIR)
    skills = []
    with _segment(request, "fs"):
        if not os.path.isdir(skills_dir):
            return {"skills": skills}
        for entry in os.scandir(skills_dir):
            if not entry.is_dir():
                continue
            if not is_within(os.path.realpath(entry.path), home):
                continue
            skill_file = os.path.join(entry.path, "SKILL.md")
            if not os.path.isfile(skill_file):
                continue
            if not is_within(os.path.realpath(skill_file), home):
                continue
            description = ""
            try:
                with open(skill_file, "r", encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        if line.startswith("description:"):
                            description = re.sub(r"^description: *", "", line.rstrip("\n"))
                            break
            except OSError:
                pass
            skills.append({"name": entry.name, "description": description, "path": skill_file})
    skills.sort(key=lambda skill: skill["name"])
    return {"skills": skills}


_SEARCH_TIMEOUT_SECONDS = 10.0


def _search_sync(q: str, path: str, target: str, excludes: list[str]) -> list[str]:
    """Bounded find-equivalent walk (maxdepth 8, 50 matches, 10s wall clock)."""
    deadline = time.monotonic() + _SEARCH_TIMEOUT_SECONDS
    files: list[str] = []
    if not os.path.isdir(target):
        return files
    pattern = f"*{q.lower()}*"

    def excluded(display: str, name: str) -> bool:
        rel = display.removeprefix("./")
        for pat in excludes:
            if pat.startswith("*"):
                if fnmatch.fnmatch(display, pat):
                    return True
            elif fnmatch.fnmatch(display, f"*/{pat}/*"):
                return True
            if fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(name, pat):
                return True
        return False

    def walk(dir_path: str, depth: int) -> None:
        if len(files) >= 50 or depth > 8:
            return
        if time.monotonic() >= deadline:
            raise HTTPException(status_code=500, detail="Search timed out")
        try:
            entries = list(os.scandir(dir_path))
        except OSError:
            return
        for entry in entries:
            if len(files) >= 50:
                return
            if time.monotonic() >= deadline:
                raise HTTPException(status_code=500, detail="Search timed out")
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            rel_posix = os.path.relpath(entry.path, target).replace(os.sep, "/")
            display = f"./{rel_posix}" if path == "." else f"{path.rstrip('/')}/{rel_posix}"
            if stat.S_ISDIR(info.st_mode):
                walk(entry.path, depth + 1)
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            if not fnmatch.fnmatchcase(entry.name.lower(), pattern):
                continue
            if excluded(display, entry.name):
                continue
            files.append(display.removeprefix("./"))

    walk(target, 1)
    return files


@router.get("/search")
async def search_files(
    request: Request,
    q: str = Query(...),
    path: str = Query("."),
    vm_name: str = Query(None),
    work_dir: str = Query(None),
    user_id: int = Depends(_require_default_node),
):
    base = resolve_work_dir(work_dir, read=True)
    target = resolve_read_path(path, work_dir)
    excludes = _get_vscode_excludes(base, "search.exclude")
    logger.info("search_files q={} path={} excludes={}", q, path, excludes)
    with _segment(request, "fs"):
        files = await asyncio.to_thread(_search_sync, q, path, target, excludes)
    return {"query": q, "files": files}


class TouchRequest(BaseModel):
    path: str
    no_create: bool = False


@router.post("/touch")
async def touch_file(
    request: Request,
    body: TouchRequest,
    vm_name: str = Query(None),
    work_dir: str = Query(None),
    user_id: int = Depends(_require_default_node),
):
    candidate = resolve_operand(body.path, work_dir)
    home = home_dir()
    parent = os.path.realpath(os.path.dirname(candidate))
    if not is_within(parent, home):
        raise outside_error()
    if not os.path.isdir(parent):
        raise HTTPException(status_code=404, detail={"reason": "missing"})
    target = os.path.join(parent, os.path.basename(candidate))
    with _segment(request, "fs"):
        try:
            if os.path.lexists(target):
                if not is_within(os.path.realpath(target), home):
                    raise denied_error()
                info = os.stat(target)
                os.utime(target, (time.time(), info.st_mtime))
            elif not body.no_create:
                with open(target, "a", encoding="utf-8"):
                    pass
                info = os.stat(target)
                os.utime(target, (time.time(), info.st_mtime))
        except HTTPException:
            raise
        except PermissionError:
            raise denied_error() from None
        except (FileNotFoundError, NotADirectoryError):
            raise HTTPException(status_code=404, detail={"reason": "missing"}) from None
        except OSError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"path": body.path, "success": True}


class MkdirRequest(BaseModel):
    path: str


@router.post("/mkdir")
async def mkdir(
    request: Request,
    body: MkdirRequest,
    vm_name: str = Query(None),
    work_dir: str = Query(None),
    user_id: int = Depends(_require_default_node),
):
    requested = body.path
    if not requested or "\0" in requested:
        raise HTTPException(status_code=400, detail="Path must not be empty or contain NUL bytes")
    if requested.endswith("/") or requested.endswith("\\"):
        raise HTTPException(status_code=400, detail="Path must not end with a slash")
    raw_basename = os.path.basename(requested)
    if not raw_basename or raw_basename in (".", ".."):
        raise HTTPException(status_code=400, detail="Basename must be a plain, non-empty name")
    candidate = resolve_operand(requested, work_dir)
    basename = os.path.basename(candidate)
    if not basename or basename in (".", ".."):
        raise HTTPException(status_code=400, detail="Basename must be a plain, non-empty name")
    home = home_dir()
    parent_real = os.path.realpath(os.path.dirname(candidate))
    if not is_within(parent_real, home):
        raise outside_error()
    if not os.path.isdir(parent_real):
        raise HTTPException(status_code=404, detail="Parent directory does not exist")
    entry = os.path.join(parent_real, basename)
    with _segment(request, "fs"):
        if os.path.lexists(entry):
            raise HTTPException(status_code=409, detail="An entry with that name already exists")
        try:
            os.mkdir(entry)
        except FileExistsError:
            raise HTTPException(status_code=409, detail="An entry with that name already exists") from None
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="Parent directory does not exist") from None
        except OSError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"path": candidate, "created": True}


class DeleteRequest(BaseModel):
    path: str


def _exact_live_note_ids(user_id: int, content_key: str) -> list[str]:
    """Live note ids whose content_key exactly equals the deleted file key."""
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


def _cleanup_notes_after_delete(user_id: int, content_key: str) -> None:
    """Soft-delete exact-match live note rows after the file is gone.

    Host refusal (for example an entity-backed note) and lookup failures are
    logged without turning the already-completed file deletion into an error.
    """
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


@router.post("/delete")
async def delete_file(
    request: Request,
    body: DeleteRequest,
    vm_name: str = Query(None),
    work_dir: str = Query(None),
    user_id: int = Depends(_require_default_node),
):
    candidate = resolve_operand(body.path, work_dir)
    home = home_dir()
    if candidate == home:
        raise HTTPException(status_code=409, detail="Y_AGENT_HOME cannot be deleted")
    parent = os.path.realpath(os.path.dirname(candidate))
    if not is_within(parent, home):
        raise outside_error()
    entry = os.path.join(parent, os.path.basename(candidate))
    with _segment(request, "fs"):
        try:
            entry_stat = os.lstat(entry)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="File does not exist") from None
        except OSError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        if stat.S_ISDIR(entry_stat.st_mode):
            raise HTTPException(status_code=409, detail="Directories cannot be deleted")
        if not (stat.S_ISREG(entry_stat.st_mode) or stat.S_ISLNK(entry_stat.st_mode)):
            raise HTTPException(status_code=409, detail="Only files and symlinks can be deleted")
        try:
            os.unlink(entry)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="File does not exist") from None
        except OSError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        content_key = os.path.relpath(entry, home)
    if content_key:
        with _segment(request, "note"):
            _cleanup_notes_after_delete(user_id, content_key)
    return {"path": body.path, "deleted": True}


class RenameRequest(BaseModel):
    path: str
    new_name: str


@router.post("/rename")
async def rename_file(
    request: Request,
    body: RenameRequest,
    vm_name: str = Query(None),
    work_dir: str = Query(None),
    user_id: int = Depends(_require_default_node),
):
    if not body.new_name or "\0" in body.new_name or "/" in body.new_name or body.new_name in (".", ".."):
        raise HTTPException(status_code=400, detail="new_name must be a plain, non-empty basename")
    candidate = resolve_operand(body.path, work_dir)
    home = home_dir()
    if candidate == home:
        raise HTTPException(status_code=409, detail="Y_AGENT_HOME cannot be renamed")
    parent = os.path.realpath(os.path.dirname(candidate))
    if not is_within(parent, home):
        raise outside_error()
    entry = os.path.join(parent, os.path.basename(candidate))
    with _segment(request, "fs"):
        try:
            entry_stat = os.lstat(entry)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="File does not exist") from None
        except OSError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        if not (
            stat.S_ISDIR(entry_stat.st_mode)
            or stat.S_ISREG(entry_stat.st_mode)
            or stat.S_ISLNK(entry_stat.st_mode)
        ):
            raise HTTPException(
                status_code=409,
                detail="Only files, directories, and symlinks can be renamed",
            )
        if body.new_name == os.path.basename(entry):
            raise HTTPException(status_code=400, detail="new_name is the same as the current name")
        dst = os.path.normpath(os.path.join(parent, body.new_name))
        dst_stat = None
        is_same_entry = False
        try:
            dst_stat = os.lstat(dst)
            is_same_entry = os.path.samestat(entry_stat, dst_stat)
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        if dst_stat is not None and not is_same_entry:
            raise HTTPException(status_code=409, detail="An entry with that name already exists")
        content_key = os.path.relpath(entry, home)
    with _segment(request, "note"):
        blocking = note_service.list_notes_at_path(user_id, content_key)
    if blocking:
        keys = [note.content_key for note in blocking[:5]]
        remainder = len(blocking) - len(keys)
        listed = ", ".join(keys) + (f", and {remainder} more" if remainder > 0 else "")
        raise HTTPException(
            status_code=409,
            detail=f"Cannot rename: notes still point at this path via content_key: {listed}",
        )
    with _segment(request, "fs"):
        try:
            os.rename(entry, dst)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="File does not exist") from None
        except OSError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
    parent_dir = os.path.dirname(body.path)
    new_path = os.path.join(parent_dir, body.new_name) if parent_dir else body.new_name
    return {"path": body.path, "new_path": new_path, "renamed": True}


class MoveRequest(BaseModel):
    sources: list[str]
    dest_dir: str


@router.post("/move")
async def move_files(
    request: Request,
    body: MoveRequest,
    vm_name: str = Query(None),
    work_dir: str = Query(None),
    user_id: int = Depends(_require_default_node),
):
    if not body.sources:
        raise HTTPException(status_code=400, detail="sources must not be empty")
    home = home_dir()

    def entry_for(path: str) -> str:
        candidate = resolve_operand(path, work_dir)
        parent = os.path.realpath(os.path.dirname(candidate))
        if not is_within(parent, home):
            raise outside_error()
        return os.path.join(parent, os.path.basename(candidate))

    dest = entry_for(body.dest_dir)
    sources = [entry_for(source) for source in body.sources]
    with _segment(request, "fs"):
        try:
            dest_is_dir = os.path.isdir(dest)
            if not dest_is_dir and len(sources) != 1:
                raise HTTPException(status_code=400, detail="Target is not a directory")
            for source in sources:
                if not os.path.lexists(source):
                    raise HTTPException(status_code=404, detail="File does not exist")
                target = os.path.join(dest, os.path.basename(source)) if dest_is_dir else dest
                target_parent = os.path.realpath(os.path.dirname(target))
                if not is_within(target_parent, home):
                    raise outside_error()
                os.rename(source, target)
        except HTTPException:
            raise
        except PermissionError:
            raise denied_error() from None
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="File does not exist") from None
        except OSError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"sources": body.sources, "dest_dir": body.dest_dir, "success": True}


@router.post("/upload")
async def upload_file(
    request: Request,
    user_id: int = Depends(_require_default_node),
):
    raise HTTPException(
        status_code=410,
        detail="Direct upload is no longer supported. Reselect the file to use the current Upload dialog.",
    )


class WriteRequest(BaseModel):
    path: str
    content: str


@router.post("/write")
async def write_file(
    request: Request,
    body: WriteRequest,
    vm_name: str = Query(None),
    work_dir: str = Query(None),
    user_id: int = Depends(_require_default_node),
):
    candidate = resolve_operand(body.path, work_dir)
    home = home_dir()
    parent = os.path.dirname(candidate)
    with _segment(request, "fs"):
        probe = parent
        while not os.path.exists(probe):
            nxt = os.path.dirname(probe)
            if nxt == probe:
                break
            probe = nxt
        if not is_within(os.path.realpath(probe), home):
            raise outside_error()
        try:
            os.makedirs(parent, exist_ok=True)
            parent_real = os.path.realpath(parent)
            if not is_within(parent_real, home):
                raise outside_error()
            target = os.path.join(parent_real, os.path.basename(candidate))
            if os.path.lexists(target) and not is_within(os.path.realpath(target), home):
                raise denied_error()
            with open(target, "wb") as fh:
                fh.write(body.content.encode("utf-8"))
        except HTTPException:
            raise
        except PermissionError:
            raise denied_error() from None
        except (FileNotFoundError, NotADirectoryError):
            raise HTTPException(status_code=404, detail={"reason": "missing"}) from None
        except OSError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"path": body.path, "success": True}


def _read_bytes_sync(target: str) -> bytes:
    with open(target, "rb") as fh:
        return fh.read()


def _image_dimensions_sync(target: str) -> list[int] | None:
    """Read only the image header (and EXIF orientation) for the display size."""
    try:
        with Image.open(target) as image:
            width, height = image.size
            orientation = image.getexif().get(_EXIF_ORIENTATION_TAG)
            if orientation in (5, 6, 7, 8):
                width, height = height, width
            if width <= 0 or height <= 0:
                return None
            return [int(width), int(height)]
    except Exception:
        return None


class ImageSizesRequest(BaseModel):
    paths: list[str]


@router.post("/image-sizes")
async def image_sizes(
    request: Request,
    body: ImageSizesRequest,
    vm_name: str = Query(None),
    work_dir: str = Query(None),
    user_id: int = Depends(_require_default_node),
):
    if len(body.paths) > _MAX_IMAGE_SIZE_BATCH_PATHS:
        raise HTTPException(
            status_code=400,
            detail=f"Too many paths (max {_MAX_IMAGE_SIZE_BATCH_PATHS})",
        )
    paths: list[str] = []
    seen: set[str] = set()
    for path in body.paths:
        if path in seen:
            continue
        seen.add(path)
        paths.append(path)
    if not paths:
        return {"sizes": {}}

    def resolve_size(path: str) -> list[int] | None:
        try:
            target = resolve_read_path(path, work_dir)
        except HTTPException:
            return None
        if not os.path.isfile(target):
            return None
        return _image_dimensions_sync(target)

    with _segment(request, "fs"):
        sizes = await asyncio.to_thread(
            lambda: {path: resolve_size(path) for path in paths}
        )
    return {"sizes": sizes}


@router.get("/raw")
async def raw_file(
    request: Request,
    path: str = Query(...),
    vm_name: str = Query(None),
    work_dir: str = Query(None),
    user_id: int = Depends(_require_default_node),
):
    target = resolve_read_path(path, work_dir)
    with _segment(request, "fs"):
        try:
            data = await asyncio.to_thread(_read_bytes_sync, target)
        except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
            raise HTTPException(status_code=404, detail={"reason": "missing"}) from None
        except PermissionError:
            raise HTTPException(status_code=403, detail={"reason": "denied"}) from None
    mime, _ = mimetypes.guess_type(path)
    return Response(content=data, media_type=mime or "application/octet-stream")


@router.get("/history")
async def file_history(
    request: Request,
    path: str = Query(...),
    vm_name: str = Query(None),
    work_dir: str = Query(None),
    user_id: int = Depends(_require_default_node),
):
    resolved_work_dir = work_dir
    if path.startswith("/") or path.startswith("~"):
        resolved_work_dir = None

    def resolve() -> Optional[str]:
        try:
            base = resolve_work_dir(resolved_work_dir, read=False) if resolved_work_dir else home_dir()
        except HTTPException:
            return None
        if not path or "\0" in path:
            return None
        if path.startswith("~"):
            candidate = os.path.expanduser(path)
        elif os.path.isabs(path):
            candidate = path
        else:
            candidate = os.path.join(base, path)
        candidate = os.path.normpath(candidate)
        if not is_within(os.path.realpath(candidate), home_dir()):
            return None
        return resolve_history_url(candidate)

    with _segment(request, "fs"):
        try:
            url = await asyncio.to_thread(resolve)
        except Exception:
            logger.exception("file history resolve failed for path={}", path)
            url = None
    return {"url": url}


_WEASYPRINT_RENDER_SCRIPT = r"""
export PATH="/usr/local/bin:$HOME/.local/bin:$PATH"
if ! command -v weasyprint >/dev/null 2>&1; then echo "__PDF_ERR__:renderer_missing"; exit 0; fi
d=$(mktemp -d) || { echo "__PDF_ERR__:render_failed:no_tmpdir"; exit 0; }
trap 'rm -rf "$d"' EXIT
if weasyprint - "$d/out.pdf" >"$d/log" 2>&1; then
  base64 "$d/out.pdf"
else
  printf '__PDF_ERR__:render_failed:'
  tail -c 400 "$d/log" 2>/dev/null | tr -d '\r' | tr '\n' ' '
fi
"""


class ExportPdfRequest(BaseModel):
    html: str
    filename: str | None = None


def _pdf_content_disposition(filename: str | None) -> str:
    # basename, drop control chars / quotes that would break the header value,
    # strip one trailing extension, force .pdf (mirrors the client's exportFilename)
    name = os.path.basename((filename or "").strip())
    name = "".join(c for c in name if c >= " " and c not in '"\\')
    stem = (re.sub(r"\.[^.]*$", "", name) or name).strip() or "export"
    full = f"{stem}.pdf"
    ascii_stem = stem.encode("ascii", "ignore").decode().strip()
    ascii_full = f"{ascii_stem}.pdf" if ascii_stem else "export.pdf"
    return f"attachment; filename=\"{ascii_full}\"; filename*=UTF-8''{quote(full)}"


@router.post("/export-pdf")
async def export_pdf(
    request: Request,
    body: ExportPdfRequest,
    vm_name: str = Query(None),
    work_dir: str = Query(None),
    user_id: int = Depends(_require_default_node),
):
    if not body.html or not body.html.strip():
        raise HTTPException(status_code=400, detail="Missing HTML payload")
    base = resolve_work_dir(work_dir, read=False)

    def render() -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", "-c", _WEASYPRINT_RENDER_SCRIPT],
            input=body.html.encode("utf-8"),
            capture_output=True,
            timeout=60,
            cwd=base,
        )

    with _segment(request, "fs"):
        try:
            completed = await asyncio.to_thread(render)
        except subprocess.TimeoutExpired:
            raise HTTPException(status_code=504, detail="PDF render timed out") from None
        output = (completed.stdout or b"").decode("utf-8", errors="replace")

    if output.startswith("__PDF_ERR__:renderer_missing"):
        raise HTTPException(
            status_code=503,
            detail="PDF renderer (WeasyPrint) is not installed on the render host",
        )
    if output.startswith("__PDF_ERR__:render_failed"):
        reason = output.split("render_failed:", 1)[-1].strip() or "unknown error"
        raise HTTPException(status_code=502, detail=f"PDF render failed: {reason[:300]}")
    try:
        pdf = base64.b64decode(output)
    except Exception:
        raise HTTPException(status_code=502, detail="PDF render produced invalid output") from None
    if pdf[:5] != b"%PDF-":
        raise HTTPException(status_code=502, detail="PDF render produced no output")

    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": _pdf_content_disposition(body.filename)},
    )


# ---------------------------------------------------------------------------
# Signed photo object routes (todo 5103). Mounted without JWT/auth middleware:
# browser uploads/downloads and host internal calls authenticate with an
# HMAC-signed token or request signature instead.
# ---------------------------------------------------------------------------

_PHOTO_ERROR_STATUS = {
    "invalid": 400,
    "not_found": 404,
    "conflict": 409,
    "forbidden": 403,
    "unavailable": 503,
}


def _photo_http_error(exc: photo_store.PhotoStoreError) -> HTTPException:
    status = _PHOTO_ERROR_STATUS.get(exc.code, 500)
    return HTTPException(status_code=status, detail={"code": exc.code, "message": str(exc)})


@photo_router.post("/upload")
async def photo_upload(request: Request, t: str = Query(...)):
    try:
        payload = photo_store.verify_photo_token(t, op="upload")
        owner = validate_photo_owner(payload.get("owner"))
        object_id = photo_store.validate_object_id(payload.get("id"))
        variant = photo_store.validate_variant(payload.get("variant"))
        checksum = photo_store.validate_sha256_b64(payload.get("sha256"))
        size = photo_store.validate_byte_count(payload.get("size"))
    except photo_store.PhotoStoreError as exc:
        raise _photo_http_error(exc) from None
    try:
        form = await request.form()
    except Exception:
        raise HTTPException(
            status_code=400,
            detail={"code": "invalid", "message": "The uploaded object could not be read."},
        ) from None
    try:
        uploads = [
            value for value in form.getlist("file") if isinstance(value, StarletteUploadFile)
        ]
        if len(uploads) != 1:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "invalid",
                    "message": "The multipart request must include exactly one file field.",
                },
            )
        upload = uploads[0]
        try:
            await asyncio.to_thread(
                photo_store.write_uploaded_object_local,
                owner,
                object_id,
                variant,
                upload.file,
                sha256_b64=checksum,
                byte_count=size,
            )
        except photo_store.PhotoStoreError as exc:
            raise _photo_http_error(exc) from None
    finally:
        try:
            for value in form.getlist("file"):
                if isinstance(value, StarletteUploadFile):
                    await value.close()
        except Exception:
            pass
    return {"ok": True}


@photo_router.api_route("/object", methods=["GET", "HEAD"])
async def photo_object(request: Request, t: str = Query(...)):
    try:
        payload = photo_store.verify_photo_token(t, op="get")
        owner = validate_photo_owner(payload.get("owner"))
        photo_id = photo_store.validate_object_id(payload.get("id"))
        variant = photo_store.validate_variant(payload.get("variant"))
        version = payload.get("version")
        disposition = payload.get("disp")
        if disposition is not None and (
            not isinstance(disposition, str)
            or "\r" in disposition
            or "\n" in disposition
            or "\0" in disposition
        ):
            raise photo_store.PhotoStoreError("The photo signature is invalid.", "forbidden")
        target = await asyncio.to_thread(
            photo_store.resolve_pinned_object_local, owner, photo_id, variant, version
        )
    except photo_store.PhotoStoreError as exc:
        raise _photo_http_error(exc) from None
    headers = {"Cache-Control": "no-store"}
    if disposition:
        headers["Content-Disposition"] = disposition
    if request.method == "HEAD":
        try:
            info = await asyncio.to_thread(os.stat, target)
        except OSError:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": "The photo object is not pinned."},
            ) from None
        headers["Content-Length"] = str(info.st_size)
        return Response(status_code=200, media_type="binary/octet-stream", headers=headers)
    try:
        return FileResponse(target, media_type="binary/octet-stream", headers=headers)
    except OSError:
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found", "message": "The photo object is not pinned."},
        ) from None


async def _signed_photo_body(request: Request) -> dict:
    body = await request.body()
    try:
        photo_store.verify_photo_request(request.method, request.url.path, body, request.headers)
    except photo_store.PhotoStoreError as exc:
        raise _photo_http_error(exc) from None
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(
            status_code=400, detail={"code": "invalid", "message": "Invalid photo request."}
        ) from None
    if not isinstance(data, dict):
        raise HTTPException(
            status_code=400, detail={"code": "invalid", "message": "Invalid photo request."}
        )
    return data


@photo_router.post("/pins")
async def photo_pins(request: Request):
    data = await _signed_photo_body(request)
    try:
        owner = validate_photo_owner(data.get("owner"))
        items = data.get("items")
        if not isinstance(items, list) or len(items) > photo_store.PHOTO_URL_BATCH_MAX:
            raise photo_store.PhotoStoreError("Invalid photo pin request.")
        checked = []
        for item in items:
            if not isinstance(item, dict):
                raise photo_store.PhotoStoreError("Invalid photo pin request.")
            checked.append((item.get("photo_id"), item.get("variant")))
        pins = await asyncio.to_thread(photo_store.read_pins_local, owner, checked)
    except photo_store.PhotoStoreError as exc:
        raise _photo_http_error(exc) from None
    return {"pins": pins}


@photo_router.post("/verify-pin")
async def photo_verify_pin(request: Request):
    data = await _signed_photo_body(request)
    try:
        owner = validate_photo_owner(data.get("owner"))
        photo_id = photo_store.validate_object_id(data.get("photo_id"))
        variant = photo_store.validate_variant(data.get("variant"))
        checksum = photo_store.validate_sha256_b64(data.get("sha256"))
        size = photo_store.validate_byte_count(data.get("byte_count"))
        result = await asyncio.to_thread(
            photo_store.verify_and_pin_local,
            owner,
            photo_id,
            variant,
            sha256_b64=checksum,
            byte_count=size,
        )
    except photo_store.PhotoStoreError as exc:
        raise _photo_http_error(exc) from None
    return result


@photo_router.post("/delete")
async def photo_delete(request: Request):
    data = await _signed_photo_body(request)
    try:
        owner = validate_photo_owner(data.get("owner"))
        photo_id = photo_store.validate_object_id(data.get("photo_id"))
        result = await asyncio.to_thread(photo_store.delete_photos_local, owner, photo_id)
    except photo_store.PhotoStoreError as exc:
        raise _photo_http_error(exc) from None
    return result


# Signed multipart upload for the file service host (todo 5103). Mounted
# without JWT/auth middleware; the HMAC token binds owner, upload id, target
# instance, exact size and checksum.
@signed_upload_router.post("/content")
async def signed_upload_content(request: Request):
    return await handle_upload_request(request, route="file", place_local=True)
