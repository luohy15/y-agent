"""Host-side short-lived cache for Bilibili cookies fetched from the Mac.

The cache lives outside the workspace at
``~/.y-agent/link-cookie-cache/bilibili-cookies.json`` with ``0700`` directory
and ``0600`` files. A valid cache short-circuits all Mac heartbeat/SSH work.
Cookie values are never logged or included in error messages.
"""

from __future__ import annotations

import fcntl
import json
import os
import secrets
import stat
import time
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

from ._bilibili import BilibiliCookieError, validate_bilibili_cookies
from ._mac_cookie_queue import MacCookieQueueError

CACHE_DIRNAME = 'link-cookie-cache'
CACHE_FILENAME = 'bilibili-cookies.json'
LOCK_FILENAME = 'bilibili-cookies.lock'
CACHE_VERSION = 1
TTL_SECONDS = 12 * 60 * 60
EXPIRY_SAFETY_SECONDS = 60
_INVALIDATING_ERROR_CODES = frozenset({
    'cookie_missing',
    'login_cookie_missing',
    'expired',
    'cookie_too_large',
})


class CookieResolution(NamedTuple):
    cookies: list[dict]
    source: str


def _default_cache_path() -> Path:
    return Path.home() / '.y-agent' / CACHE_DIRNAME / CACHE_FILENAME


def _resolve_cache_path(cache_path: str | os.PathLike | None) -> Path:
    if cache_path is not None:
        return Path(cache_path)
    return _default_cache_path()


def _fetch_from_mac() -> tuple[list[dict], float | None]:
    from ._mac_cookie_queue import fetch_bilibili_cookies_with_meta

    return fetch_bilibili_cookies_with_meta()


def _ensure_cache_dir(directory: Path) -> None:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(directory, 0o700)


@contextmanager
def _cache_lock(cache_path: Path):
    directory = cache_path.parent
    _ensure_cache_dir(directory)
    lock_path = directory / LOCK_FILENAME
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _remove_cache_file(cache_path: Path) -> None:
    try:
        cache_path.unlink()
    except FileNotFoundError:
        pass


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _load_cache(cache_path: Path, now: float) -> list[dict] | None:
    """Return validated cookies for a live cache, or delete and return None."""
    try:
        st = os.lstat(cache_path)
    except FileNotFoundError:
        return None
    except OSError:
        return None
    if (
        not stat.S_ISREG(st.st_mode)
        or st.st_uid != os.getuid()
        or stat.S_IMODE(st.st_mode) != 0o600
    ):
        _remove_cache_file(cache_path)
        return None
    try:
        payload = json.loads(cache_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        _remove_cache_file(cache_path)
        return None
    if not isinstance(payload, dict) or payload.get('version') != CACHE_VERSION:
        _remove_cache_file(cache_path)
        return None
    fetched_at = payload.get('fetched_at')
    expires_at = payload.get('expires_at')
    if not _is_number(fetched_at) or not _is_number(expires_at):
        _remove_cache_file(cache_path)
        return None
    if float(expires_at) <= float(fetched_at):
        _remove_cache_file(cache_path)
        return None
    if float(expires_at) <= now:
        _remove_cache_file(cache_path)
        return None
    try:
        cookies = validate_bilibili_cookies(payload.get('cookies'))
    except (BilibiliCookieError, TypeError):
        _remove_cache_file(cache_path)
        return None
    return cookies


def _write_cache(
    cache_path: Path,
    cookies: list[dict],
    *,
    fetched_at: float,
    earliest_expiry_unix: float | None,
) -> None:
    expires_at = fetched_at + TTL_SECONDS
    if earliest_expiry_unix is not None:
        expires_at = min(expires_at, float(earliest_expiry_unix) - EXPIRY_SAFETY_SECONDS)
    if expires_at <= fetched_at:
        _remove_cache_file(cache_path)
        return
    payload = {
        'version': CACHE_VERSION,
        'fetched_at': fetched_at,
        'expires_at': expires_at,
        'cookies': cookies,
    }
    data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    directory = cache_path.parent
    _ensure_cache_dir(directory)
    temp_path = directory / f'.{cache_path.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp'
    fd: int | None = None
    try:
        fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'wb') as handle:
            fd = None
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, cache_path)
        try:
            dir_fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    finally:
        if fd is not None:
            os.close(fd)
        try:
            temp_path.unlink()
        except FileNotFoundError:
            pass


def invalidate_bilibili_cookie_cache(cache_path: str | os.PathLike | None = None) -> None:
    """Delete the cached cookies under the cache lock, if the cache exists."""
    path = _resolve_cache_path(cache_path)
    if not path.parent.exists():
        return
    with _cache_lock(path):
        _remove_cache_file(path)


def resolve_bilibili_cookies(
    refresh: bool = False,
    no_cache: bool = False,
    *,
    cache_path: str | os.PathLike | None = None,
    fetcher=None,
    now: float | None = None,
) -> CookieResolution:
    """Resolve Bilibili cookies from the host cache, falling back to the Mac.

    ``refresh`` ignores a cached entry and overwrites it from the Mac.
    ``no_cache`` bypasses the cache entirely without reading, writing, or
    deleting it. Cache and Mac fetches are serialized by an independent lock
    file so concurrent callers trigger at most one Mac request.
    """
    fetch = fetcher or _fetch_from_mac

    def current_time() -> float:
        return time.time() if now is None else float(now)

    if no_cache:
        cookies, _earliest = fetch()
        cookies = validate_bilibili_cookies(cookies)
        return CookieResolution(cookies=cookies, source='mac')

    path = _resolve_cache_path(cache_path)
    with _cache_lock(path):
        if not refresh:
            cached = _load_cache(path, current_time())
            if cached is not None:
                return CookieResolution(cookies=cached, source='cache')
        try:
            cookies, earliest_expiry_unix = fetch()
            cookies = validate_bilibili_cookies(cookies)
        except (MacCookieQueueError, BilibiliCookieError) as exc:
            if getattr(exc, 'code', None) in _INVALIDATING_ERROR_CODES:
                _remove_cache_file(path)
            raise
        _write_cache(
            path,
            cookies,
            fetched_at=current_time(),
            earliest_expiry_unix=earliest_expiry_unix,
        )
        return CookieResolution(cookies=cookies, source='mac')
