"""Owner-shared Bilibili cookie cache and Mac request/result channel.

Replaces the host-local `~/.y-agent/link-cookie-cache` file and the `ssh mac`
file queue: the cache lives in `link_cookie_state`, and the Mac LaunchAgent
polls an authenticated API for pending extraction requests and posts results.
Cookie values are only stored in encrypted-capable `cookies` columns and are
never logged or included in error messages.
"""

from __future__ import annotations

import json
import secrets
import time
from typing import NamedTuple

from storage.database.base import get_db
from storage.entity.link_cookie import LinkCookieRequestEntity, LinkCookieStateEntity

CACHE_VERSION = 1
TTL_SECONDS = 12 * 60 * 60
EXPIRY_SAFETY_SECONDS = 60
REQUEST_TTL_SECONDS = 60
WAIT_TIMEOUT_SECONDS = 30.0
HEARTBEAT_MAX_AGE_SECONDS = 30.0
POLL_INTERVAL_SECONDS = 0.25

BILIBILI_COOKIE_DOMAIN = '.bilibili.com'
BILIBILI_LOGIN_KEYS = ('SESSDATA', 'bili_jct', 'DedeUserID')
BILIBILI_COOKIE_MAX_BYTES = 7000
BILIBILI_COOKIE_HARD_LIMIT = 8192

KNOWN_ERROR_CODES = (
    'keychain_unavailable',
    'login_cookie_missing',
    'cookie_missing',
    'cookie_too_large',
    'invalid_request',
    'expired',
    'timeout',
    'extract_failed',
)
_INVALIDATING_ERROR_CODES = frozenset({
    'cookie_missing',
    'login_cookie_missing',
    'expired',
    'cookie_too_large',
})
_RESULT_ERROR_MESSAGES = {
    'login_cookie_missing': (
        'login_cookie_missing: Bilibili login cookie missing (SESSDATA, bili_jct, DedeUserID); '
        'sign in to Bilibili in Chrome on the Mac and retry'
    ),
    'cookie_missing': (
        'cookie_missing: No .bilibili.com cookies found in Chrome on the Mac; '
        'sign in to Bilibili and retry'
    ),
    'cookie_too_large': (
        'cookie_too_large: Bilibili cookie payload too large for Oxylabs '
        f'(limit {BILIBILI_COOKIE_MAX_BYTES} bytes)'
    ),
    'keychain_unavailable': (
        'keychain_unavailable: Mac Chrome keychain unavailable; '
        'keep the Mac awake and unlocked and retry'
    ),
    'timeout': 'timeout: Mac cookie extraction timed out',
    'expired': 'expired: Mac cookie request expired before the watcher handled it',
    'invalid_request': 'extract_failed: the Mac cookie watcher rejected the request',
    'extract_failed': 'extract_failed: Mac cookie extraction failed',
}


class BilibiliCookieError(ValueError):
    """A readable Bilibili cookie failure with a stable machine code."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{message} ({code})")
        self.code = code


class BilibiliAuthError(Exception):
    """Bilibili rejected the supplied login cookie on an authenticated API."""


class MacCookieQueueError(RuntimeError):
    """A clean, user-readable Mac cookie queue failure."""

    def __init__(self, message: str, *, code: str | None = None):
        super().__init__(message)
        self.code = code or 'extract_failed'


class CookieRequestNotFound(Exception):
    pass


class CookieRequestInvalid(Exception):
    pass


class CookieResolution(NamedTuple):
    cookies: list[dict]
    source: str


def filter_bilibili_cookies(cookies) -> list[dict]:
    """Keep only `.bilibili.com` entries and return Oxylabs `{key, value}` rows."""
    if not isinstance(cookies, (list, tuple)):
        return []
    filtered: list[dict] = []
    for item in cookies:
        if not isinstance(item, dict):
            continue
        domain = item.get('domain')
        if domain is not None and domain != BILIBILI_COOKIE_DOMAIN:
            continue
        key = item.get('key') if 'key' in item else item.get('name')
        value = item.get('value')
        if not isinstance(key, str) or not isinstance(value, str):
            continue
        if not key or not value:
            continue
        filtered.append({'key': key, 'value': value})
    return filtered


def validate_bilibili_cookies(cookies) -> list[dict]:
    """Filter, check login keys, and enforce the 7,000-byte precheck."""
    filtered = filter_bilibili_cookies(cookies)
    if not filtered:
        raise BilibiliCookieError(
            'cookie_missing',
            'No .bilibili.com cookies found; sign in to Bilibili in Chrome on the Mac',
        )
    names = {item['key'] for item in filtered}
    missing = [key for key in BILIBILI_LOGIN_KEYS if key not in names]
    if missing:
        raise BilibiliCookieError(
            'login_cookie_missing',
            f"Bilibili login cookie missing ({', '.join(missing)}); sign in to Bilibili in Chrome on the Mac",
        )
    size = len(json.dumps(filtered, ensure_ascii=False).encode('utf-8'))
    if size > BILIBILI_COOKIE_MAX_BYTES or size > BILIBILI_COOKIE_HARD_LIMIT:
        raise BilibiliCookieError(
            'cookie_too_large',
            f'Bilibili cookie payload too large for Oxylabs: {size} bytes exceeds '
            f'{BILIBILI_COOKIE_MAX_BYTES}-byte limit',
        )
    return filtered


def _utc_iso(timestamp: float) -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(timestamp))


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _result_error(request_id: str, error_code: object) -> MacCookieQueueError:
    code = error_code if isinstance(error_code, str) and error_code in KNOWN_ERROR_CODES else 'extract_failed'
    message = _RESULT_ERROR_MESSAGES.get(code, _RESULT_ERROR_MESSAGES['extract_failed'])
    return MacCookieQueueError(f'{message} [request {request_id[:8]}]', code=code)


def _get_state(session, user_id: int, *, create: bool = False) -> LinkCookieStateEntity | None:
    state = (
        session.query(LinkCookieStateEntity)
        .filter_by(user_id=user_id)
        .with_for_update()
        .first()
    )
    if state is None and create:
        state = LinkCookieStateEntity(user_id=user_id)
        session.add(state)
        session.flush()
    return state


def _clear_cache(state: LinkCookieStateEntity) -> None:
    state.cookies = None
    state.fetched_at_unix = None
    state.expires_at_unix = None


def record_watcher_poll(user_id: int, now: float | None = None) -> None:
    now_ts = time.time() if now is None else float(now)
    with get_db() as session:
        state = _get_state(session, user_id, create=True)
        state.watcher_last_seen_at_unix = now_ts


def poll_pending_request(user_id: int, now: float | None = None) -> dict | None:
    """Update the Mac watcher heartbeat and return the oldest live pending request."""
    now_ts = time.time() if now is None else float(now)
    with get_db() as session:
        state = _get_state(session, user_id, create=True)
        state.watcher_last_seen_at_unix = now_ts
        row = (
            session.query(LinkCookieRequestEntity)
            .filter(
                LinkCookieRequestEntity.user_id == user_id,
                LinkCookieRequestEntity.status == 'pending',
                LinkCookieRequestEntity.expires_at_unix > now_ts,
            )
            .order_by(
                LinkCookieRequestEntity.created_at_unix.asc(),
                LinkCookieRequestEntity.request_id.asc(),
            )
            .first()
        )
        if row is None:
            return None
        return {
            'version': CACHE_VERSION,
            'request_id': row.request_id,
            'provider': 'bilibili',
            'created_at': row.created_at,
            'expires_at': _utc_iso(row.expires_at_unix),
        }


def _check_heartbeat(user_id: int, now: float, max_age: float = HEARTBEAT_MAX_AGE_SECONDS) -> None:
    with get_db() as session:
        state = session.query(LinkCookieStateEntity).filter_by(user_id=user_id).first()
        last_seen = state.watcher_last_seen_at_unix if state is not None else None
    if not _is_number(last_seen):
        raise MacCookieQueueError(
            'mac_unavailable: Mac cookie watcher heartbeat unavailable; '
            'ensure the Mac is awake and the LaunchAgent is loaded',
            code='mac_unavailable',
        )
    age = now - float(last_seen)
    if age > max_age:
        raise MacCookieQueueError(
            f'mac_unavailable: Mac cookie watcher heartbeat is stale ({int(age)}s old)',
            code='mac_unavailable',
        )


def _create_request(user_id: int, now: float, request_ttl: int) -> tuple[str, float]:
    request_id = secrets.token_hex(16)
    expires_at_unix = now + request_ttl
    with get_db() as session:
        session.add(LinkCookieRequestEntity(
            request_id=request_id,
            user_id=user_id,
            status='pending',
            expires_at_unix=expires_at_unix,
        ))
    return request_id, expires_at_unix


def _load_cached(user_id: int, now: float) -> list[dict] | None:
    with get_db() as session:
        state = _get_state(session, user_id)
        if state is None or state.cookies is None:
            return None
        fetched_at = state.fetched_at_unix
        expires_at = state.expires_at_unix
        if not _is_number(fetched_at) or not _is_number(expires_at):
            _clear_cache(state)
            return None
        if float(expires_at) <= float(fetched_at) or float(expires_at) <= now:
            _clear_cache(state)
            return None
        try:
            return validate_bilibili_cookies(state.cookies)
        except (BilibiliCookieError, TypeError):
            _clear_cache(state)
            return None


def _write_cache(
    user_id: int,
    cookies: list[dict],
    *,
    fetched_at: float,
    earliest_expiry_unix: float | None,
) -> None:
    expires_at = fetched_at + TTL_SECONDS
    if earliest_expiry_unix is not None:
        expires_at = min(expires_at, float(earliest_expiry_unix) - EXPIRY_SAFETY_SECONDS)
    with get_db() as session:
        state = _get_state(session, user_id, create=True)
        if expires_at <= fetched_at:
            _clear_cache(state)
            return
        state.cookies = cookies
        state.fetched_at_unix = fetched_at
        state.expires_at_unix = expires_at


def invalidate_bilibili_cookie_cache(user_id: int) -> None:
    with get_db() as session:
        state = _get_state(session, user_id)
        if state is not None:
            _clear_cache(state)


def _request_from_mac(
    user_id: int,
    *,
    wait_timeout: float,
    poll_interval: float,
    request_ttl: int,
) -> tuple[list[dict], float | None]:
    now_ts = time.time()
    _check_heartbeat(user_id, now_ts)
    request_id, expires_at_unix = _create_request(user_id, now_ts, request_ttl)
    deadline = time.monotonic() + wait_timeout
    while True:
        with get_db() as session:
            row = (
                session.query(LinkCookieRequestEntity)
                .filter_by(user_id=user_id, request_id=request_id)
                .first()
            )
            if row is not None and row.status == 'done':
                raw = row.cookies
                earliest = row.earliest_expiry_unix
                outcome = ('done', None)
            elif row is not None and row.status == 'failed':
                outcome = ('failed', row.error_code)
            else:
                outcome = ('pending', None)
            if outcome[0] != 'pending':
                break
            if time.time() > expires_at_unix:
                row = (
                    session.query(LinkCookieRequestEntity)
                    .filter_by(user_id=user_id, request_id=request_id)
                    .with_for_update()
                    .first()
                )
                if row is not None and row.status == 'pending':
                    row.status = 'failed'
                    row.error_code = 'expired'
                outcome = ('failed', 'expired')
                break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            with get_db() as session:
                row = (
                    session.query(LinkCookieRequestEntity)
                    .filter_by(user_id=user_id, request_id=request_id)
                    .with_for_update()
                    .first()
                )
                if row is not None and row.status == 'pending':
                    row.status = 'failed'
                    row.error_code = 'timeout'
            raise MacCookieQueueError(
                f'timeout: Mac cookie request timed out after {int(wait_timeout)}s',
                code='timeout',
            )
        time.sleep(min(poll_interval, remaining))
    if outcome[0] == 'failed':
        raise _result_error(request_id, outcome[1])
    return raw, earliest


def resolve_bilibili_cookies(
    user_id: int,
    refresh: bool = False,
    no_cache: bool = False,
    *,
    wait_timeout: float = WAIT_TIMEOUT_SECONDS,
    poll_interval: float = POLL_INTERVAL_SECONDS,
    request_ttl: int = REQUEST_TTL_SECONDS,
) -> CookieResolution:
    """Resolve Bilibili cookies from the owner cache or the Mac API channel."""
    if no_cache:
        raw_cookies, _earliest = _request_from_mac(
            user_id,
            wait_timeout=wait_timeout,
            poll_interval=poll_interval,
            request_ttl=request_ttl,
        )
        return CookieResolution(cookies=validate_bilibili_cookies(raw_cookies), source='mac')

    if not refresh:
        cached = _load_cached(user_id, time.time())
        if cached is not None:
            return CookieResolution(cookies=cached, source='cache')

    try:
        raw_cookies, earliest_expiry_unix = _request_from_mac(
            user_id,
            wait_timeout=wait_timeout,
            poll_interval=poll_interval,
            request_ttl=request_ttl,
        )
        cookies = validate_bilibili_cookies(raw_cookies)
    except (MacCookieQueueError, BilibiliCookieError) as exc:
        if getattr(exc, 'code', None) in _INVALIDATING_ERROR_CODES:
            invalidate_bilibili_cookie_cache(user_id)
        raise
    _write_cache(
        user_id,
        cookies,
        fetched_at=time.time(),
        earliest_expiry_unix=earliest_expiry_unix,
    )
    return CookieResolution(cookies=cookies, source='mac')


def _validate_result_payload(payload: dict, *, request_id: str) -> tuple[list[dict], float | None]:
    if not isinstance(payload, dict):
        raise CookieRequestInvalid('cookie result must be a JSON object')
    if payload.get('request_id') not in (None, request_id):
        raise CookieRequestInvalid('cookie result request_id mismatch')
    provider = payload.get('provider')
    if provider is not None and provider != 'bilibili':
        raise CookieRequestInvalid('cookie result provider mismatch')
    status = payload.get('status')
    if status == 'failed':
        code = payload.get('error_code')
        if code not in KNOWN_ERROR_CODES:
            code = 'extract_failed'
        raise _ResultFailed(code)
    if status != 'ok':
        raise CookieRequestInvalid('cookie result status must be ok or failed')
    raw_cookies = payload.get('cookies')
    if not isinstance(raw_cookies, list) or not raw_cookies:
        raise CookieRequestInvalid('cookie result has no cookies')
    cleaned: list[dict] = []
    for item in raw_cookies:
        if not isinstance(item, dict):
            raise CookieRequestInvalid('cookie result entry is not an object')
        key = item.get('key')
        value = item.get('value')
        if not isinstance(key, str) or not isinstance(value, str) or not key or not value:
            raise CookieRequestInvalid('cookie result entry is invalid')
        cleaned.append({'key': key, 'value': value})
    try:
        cookies = validate_bilibili_cookies(cleaned)
    except BilibiliCookieError as exc:
        raise _ResultFailed(exc.code) from exc
    earliest_raw = payload.get('earliest_expiry_unix')
    if earliest_raw is not None:
        if isinstance(earliest_raw, bool) or not isinstance(earliest_raw, (int, float)):
            raise CookieRequestInvalid('earliest_expiry_unix must be a number')
        earliest = float(earliest_raw)
    else:
        earliest = None
    return cookies, earliest


class _ResultFailed(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def submit_cookie_result(user_id: int, request_id: str, payload: dict) -> dict:
    """Store a Mac watcher result for one owned request."""
    try:
        cookies, earliest = _validate_result_payload(payload, request_id=request_id)
        failed_code = None
    except _ResultFailed as exc:
        cookies, earliest = None, None
        failed_code = exc.code
    with get_db() as session:
        row = (
            session.query(LinkCookieRequestEntity)
            .filter_by(user_id=user_id, request_id=request_id)
            .with_for_update()
            .first()
        )
        if row is None:
            raise CookieRequestNotFound(request_id)
        if row.status in ('done', 'failed'):
            return {'status': row.status, 'error_code': row.error_code}
        if time.time() > row.expires_at_unix:
            row.status = 'failed'
            row.error_code = 'expired'
            return {'status': row.status, 'error_code': row.error_code}
        if failed_code is not None:
            row.status = 'failed'
            row.error_code = failed_code
            row.cookies = None
        else:
            row.status = 'done'
            row.error_code = None
            row.cookies = cookies
            row.earliest_expiry_unix = earliest
        return {'status': row.status, 'error_code': row.error_code}
