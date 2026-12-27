"""Workspace path confinement for the EC2 file service (todo 5087).

Every request path must resolve, after symlinks, inside ``Y_AGENT_HOME``.
Read routes reject escapes with 403 ``denied``; mutating routes keep the
historical 400 ``Path is outside Y_AGENT_HOME`` wording.
"""

from __future__ import annotations

import os
from typing import Optional

from fastapi import HTTPException


def home_dir() -> str:
    raw = os.environ.get("Y_AGENT_HOME") or "/Users/roy/luohy15"
    return os.path.realpath(os.path.expanduser(raw))


def is_within(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:
        return False


def outside_error() -> HTTPException:
    return HTTPException(status_code=400, detail="Path is outside Y_AGENT_HOME")


def denied_error() -> HTTPException:
    return HTTPException(status_code=403, detail={"reason": "denied"})


def _resolve_base(work_dir: Optional[str], *, read: bool) -> str:
    home = home_dir()
    if not work_dir:
        return home
    if "\0" in work_dir:
        raise HTTPException(
            status_code=400,
            detail="Path must not be empty or contain NUL bytes",
        )
    base = os.path.expanduser(work_dir)
    if not os.path.isabs(base):
        base = os.path.join(home, base)
    base = os.path.normpath(base)
    if not is_within(os.path.realpath(base), home):
        raise denied_error() if read else outside_error()
    return base


def resolve_work_dir(work_dir: Optional[str], *, read: bool = True) -> str:
    """Resolve the request base directory (defaults to Y_AGENT_HOME)."""
    return _resolve_base(work_dir, read=read)


def resolve_read_path(path: str, work_dir: Optional[str]) -> str:
    """Return the realpath of a read/list/stat target confined to Y_AGENT_HOME."""
    if not isinstance(path, str) or path == "":
        raise HTTPException(status_code=404, detail={"reason": "missing"})
    if "\0" in path:
        raise HTTPException(
            status_code=400,
            detail="Path must not be empty or contain NUL bytes",
        )
    if path.startswith("~"):
        candidate = os.path.expanduser(path)
    elif os.path.isabs(path):
        candidate = path
    else:
        candidate = os.path.join(resolve_work_dir(work_dir, read=True), path)
    real = os.path.realpath(candidate)
    if not is_within(real, home_dir()):
        raise denied_error()
    return real


def validate_photo_owner(owner) -> str:
    """Validate the signed photo owner segment (one confined path component)."""
    from storage.service import photo_store

    return photo_store.validate_owner_segment(owner)


def resolve_operand(path: str, work_dir: Optional[str]) -> str:
    """Resolve a create/delete/rename/move target to a normalized logical path.

    The lexical path must stay inside Y_AGENT_HOME; callers additionally check
    the realpath of the parent before touching the filesystem.
    """
    if not isinstance(path, str) or not path or "\0" in path:
        raise HTTPException(
            status_code=400,
            detail="Path must not be empty or contain NUL bytes",
        )
    if path.startswith("~"):
        candidate = os.path.expanduser(path)
    elif os.path.isabs(path):
        candidate = path
    else:
        candidate = os.path.join(resolve_work_dir(work_dir, read=False), path)
    candidate = os.path.normpath(candidate)
    if not is_within(candidate, home_dir()):
        raise outside_error()
    return candidate
