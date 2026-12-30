"""Shared spool for merging Telegram photo album updates.

Telegram delivers an album as one update per photo, all sharing
``media_group_id``. The API runs multiple workers on one host, so album
updates are collected in a shared directory guarded by ``fcntl.flock`` and
atomic file replacement. After a quiet window only one caller becomes the
finalizer and returns the merged updates ordered by ``message_id``; the
sibling callers return ``None``.
"""

import asyncio
import fcntl
import hashlib
import json
import os
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

_CLEANUP_AGE_SECONDS = 300


def _spool_dir() -> Path:
    override = os.environ.get("Y_AGENT_TELEGRAM_ALBUM_DIR")
    root = Path(override) if override else Path(tempfile.gettempdir()) / "y-agent-telegram-albums"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _group_key(message: dict) -> str:
    chat_id = (message.get("chat") or {}).get("id")
    raw = f"{chat_id}:{message.get('media_group_id')}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


@contextmanager
def _locked(directory: Path):
    lock_path = directory / ".lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _state_path(directory: Path, key: str) -> Path:
    return directory / f"{key}.json"


def _read_state(path: Path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None


def _write_state(path: Path, state: dict) -> None:
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False)
    os.replace(tmp, path)


def _cleanup(directory: Path, now: float) -> None:
    cutoff = now - _CLEANUP_AGE_SECONDS
    try:
        entries = list(directory.iterdir())
    except OSError:
        return
    for entry in entries:
        if entry.name == ".lock":
            continue
        try:
            if entry.stat().st_mtime < cutoff:
                entry.unlink()
        except OSError:
            continue


def _message_id_key(message: dict) -> str:
    return str(message.get("message_id"))


def enqueue_album_update(message: dict) -> bool:
    """Add one album update to the shared spool without waiting.

    Returns ``True`` when the message was added, or ``False`` when it has no
    ``media_group_id`` or ``message_id``.
    """
    if not message.get("media_group_id") or message.get("message_id") is None:
        return False
    directory = _spool_dir()
    path = _state_path(directory, _group_key(message))
    with _locked(directory):
        now = time.time()
        _cleanup(directory, now)
        state = _read_state(path) or {"items": {}, "last_update": now, "finalizer": None}
        state["items"][_message_id_key(message)] = message
        state["last_update"] = now
        _write_state(path, state)
    return True


async def wait_for_album_update(
    message: dict,
    *,
    quiet_seconds: float = 1.0,
    poll_seconds: float = 0.05,
):
    """Wait for the quiet window and return the merged album updates.

    Returns the merged updates ordered by ``message_id`` for the single
    finalizer, or ``None`` for concurrent siblings (and when the message has
    no ``media_group_id`` or ``message_id``). The update must already have
    been added with ``enqueue_album_update``.
    """
    if not message.get("media_group_id") or message.get("message_id") is None:
        return None
    directory = _spool_dir()
    path = _state_path(directory, _group_key(message))
    token = uuid.uuid4().hex

    while True:
        await asyncio.sleep(poll_seconds)
        with _locked(directory):
            state = _read_state(path)
            if state is None:
                return None
            if state.get("finalizer"):
                return None
            now = time.time()
            if now - state.get("last_update", now) < quiet_seconds:
                continue
            state["finalizer"] = token
            _write_state(path, state)
            items = state.get("items", {})
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            ordered = sorted(
                items.items(),
                key=lambda pair: int(pair[0]) if pair[0].lstrip("-").isdigit() else pair[0],
            )
            return [item for _key, item in ordered]


async def collect_album_update(
    message: dict,
    *,
    quiet_seconds: float = 1.0,
    poll_seconds: float = 0.05,
):
    """Add one album update to the spool and wait for the quiet window."""
    if not enqueue_album_update(message):
        return None
    return await wait_for_album_update(
        message, quiet_seconds=quiet_seconds, poll_seconds=poll_seconds,
    )
