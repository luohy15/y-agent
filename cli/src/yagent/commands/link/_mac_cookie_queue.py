"""Host-side client for the Mac Bilibili cookie queue.

Talks to the Mac only through fixed ``ssh mac`` commands. Request JSON goes
over stdin; the remote command line contains only the validated request id
and fixed paths. Cookie values stay in memory and are never logged.
"""

from __future__ import annotations

import json
import re
import secrets
import shlex
import subprocess
import time
from datetime import datetime, timezone

from ._bilibili import (
    BILIBILI_COOKIE_HARD_LIMIT,
    BILIBILI_COOKIE_MAX_BYTES,
    BILIBILI_LOGIN_KEYS,
    BilibiliCookieError,
    validate_bilibili_cookies,
)

SSH_TARGET = 'mac'
QUEUE_ROOT = '/Users/roy/.y-agent/link-cookie-queue'
REQUEST_ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,128}$')
REQUEST_TTL_SECONDS = 60
WAIT_TIMEOUT_SECONDS = 30.0
HEARTBEAT_MAX_AGE_SECONDS = 30.0
POLL_INTERVAL_SECONDS = 1.0
SSH_TIMEOUT_SECONDS = 10.0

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
    'expired': 'timeout: Mac cookie request expired before the watcher handled it',
    'invalid_request': 'extract_failed: the Mac cookie watcher rejected the request',
    'extract_failed': 'extract_failed: Mac cookie extraction failed',
}


class MacCookieQueueError(RuntimeError):
    """A clean, user-readable Mac cookie queue failure."""

    def __init__(self, message: str, *, code: str | None = None):
        super().__init__(message)
        self.code = code or 'extract_failed'


def _utc_iso(timestamp: float) -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(timestamp))


def _run_ssh(
    command: str,
    *,
    stdin_text: str | None = None,
    target: str = SSH_TARGET,
    timeout: float = SSH_TIMEOUT_SECONDS,
) -> subprocess.CompletedProcess:
    argv = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5', target, command]
    kwargs: dict = {
        'capture_output': True,
        'text': True,
        'timeout': timeout,
    }
    if stdin_text is None:
        kwargs['stdin'] = subprocess.DEVNULL
    else:
        kwargs['input'] = stdin_text
    try:
        return subprocess.run(argv, **kwargs)
    except subprocess.TimeoutExpired as exc:
        raise MacCookieQueueError(
            'mac_unavailable: ssh mac timed out while contacting the cookie watcher',
            code='mac_unavailable',
        ) from exc
    except OSError as exc:
        raise MacCookieQueueError(
            'mac_unavailable: ssh mac could not be started',
            code='mac_unavailable',
        ) from exc


def _heartbeat_timestamp(raw: str) -> float | None:
    try:
        payload = json.loads(raw)
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    updated = payload.get('updated_at_unix')
    if isinstance(updated, (int, float)):
        return float(updated)
    updated_iso = payload.get('updated_at')
    if isinstance(updated_iso, str) and updated_iso:
        try:
            parsed = datetime.fromisoformat(updated_iso.replace('Z', '+00:00'))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    return None


def _check_heartbeat(
    *,
    target: str,
    queue_root: str,
    max_age: float,
) -> None:
    q = shlex.quote(queue_root)
    proc = _run_ssh(f'cat {q}/heartbeat.json 2>/dev/null', target=target)
    if proc.returncode != 0:
        raise MacCookieQueueError(
            'mac_unavailable: Mac cookie watcher heartbeat unavailable; '
            'ensure the Mac is awake and the LaunchAgent is loaded',
            code='mac_unavailable',
        )
    updated = _heartbeat_timestamp(proc.stdout)
    if updated is None:
        raise MacCookieQueueError(
            'mac_unavailable: Mac cookie watcher heartbeat is unreadable',
            code='mac_unavailable',
        )
    age = time.time() - updated
    if age > max_age:
        raise MacCookieQueueError(
            f'mac_unavailable: Mac cookie watcher heartbeat is stale ({int(age)}s old)',
            code='mac_unavailable',
        )


def _deliver_request(
    request_json: str,
    *,
    request_id: str,
    target: str,
    queue_root: str,
) -> None:
    q = shlex.quote(queue_root)
    quoted_id = shlex.quote(request_id)
    command = (
        f'umask 077 && mkdir -p {q}/inbox && '
        f'tmp={q}/inbox/{quoted_id}.json.tmp.$$ && '
        f'cat > "$tmp" && mv "$tmp" {q}/inbox/{quoted_id}.json'
    )
    proc = _run_ssh(command, stdin_text=request_json, target=target)
    if proc.returncode != 0:
        raise MacCookieQueueError(
            'mac_unavailable: could not deliver the cookie request to Mac',
            code='mac_unavailable',
        )


def _read_result_command(request_id: str, queue_root: str) -> str:
    q = shlex.quote(queue_root)
    quoted_id = shlex.quote(request_id)
    return f'cat {q}/outbox/{quoted_id}.result.json 2>/dev/null'


def _cleanup(request_id: str, *, target: str, queue_root: str) -> None:
    q = shlex.quote(queue_root)
    quoted_id = shlex.quote(request_id)
    command = (
        f'rm -f {q}/inbox/{quoted_id}.json '
        f'{q}/processing/{quoted_id}.json '
        f'{q}/outbox/{quoted_id}.result.json'
    )
    try:
        _run_ssh(command, target=target)
    except Exception:
        pass


def _result_error(request_id: str, error_code: object) -> MacCookieQueueError:
    code = error_code if isinstance(error_code, str) else 'extract_failed'
    message = _RESULT_ERROR_MESSAGES.get(code, _RESULT_ERROR_MESSAGES['extract_failed'])
    return MacCookieQueueError(
        f'{message} [request {request_id[:8]}]',
        code=code,
    )


def _validate_result(payload: object, *, request_id: str) -> tuple[list[dict], float | None]:
    if not isinstance(payload, dict):
        raise _result_error(request_id, 'extract_failed')
    if payload.get('request_id') != request_id:
        raise _result_error(request_id, 'extract_failed')
    status = payload.get('status')
    if status == 'failed':
        raise _result_error(request_id, payload.get('error_code'))
    if status != 'ok':
        raise _result_error(request_id, 'extract_failed')
    provider = payload.get('provider')
    if provider is not None and provider != 'bilibili':
        raise _result_error(request_id, 'extract_failed')
    cookies = payload.get('cookies')
    if not isinstance(cookies, list) or not cookies:
        raise _result_error(request_id, 'cookie_missing')
    cleaned: list[dict] = []
    for item in cookies:
        if not isinstance(item, dict):
            raise _result_error(request_id, 'extract_failed')
        key = item.get('key')
        value = item.get('value')
        if not isinstance(key, str) or not isinstance(value, str) or not key or not value:
            raise _result_error(request_id, 'extract_failed')
        cleaned.append({'key': key, 'value': value})
    names = {item['key'] for item in cleaned}
    if not set(BILIBILI_LOGIN_KEYS).issubset(names):
        raise _result_error(request_id, 'login_cookie_missing')
    size = len(json.dumps(cleaned, ensure_ascii=False).encode('utf-8'))
    if size > BILIBILI_COOKIE_MAX_BYTES or size > BILIBILI_COOKIE_HARD_LIMIT:
        raise _result_error(request_id, 'cookie_too_large')
    earliest_raw = payload.get('earliest_expiry_unix')
    if earliest_raw is not None:
        if isinstance(earliest_raw, bool) or not isinstance(earliest_raw, (int, float)):
            raise _result_error(request_id, 'extract_failed')
        earliest_expiry_unix: float | None = float(earliest_raw)
    else:
        earliest_expiry_unix = None
    try:
        return validate_bilibili_cookies(cleaned), earliest_expiry_unix
    except BilibiliCookieError as exc:
        raise _result_error(request_id, exc.code) from exc


def fetch_bilibili_cookies_with_meta(
    *,
    target: str = SSH_TARGET,
    queue_root: str = QUEUE_ROOT,
    wait_timeout: float = WAIT_TIMEOUT_SECONDS,
    heartbeat_max_age: float = HEARTBEAT_MAX_AGE_SECONDS,
    poll_interval: float = POLL_INTERVAL_SECONDS,
    request_ttl: int = REQUEST_TTL_SECONDS,
) -> tuple[list[dict], float | None]:
    """Request `.bilibili.com` cookies and their earliest Chrome expiry from the Mac."""
    _check_heartbeat(target=target, queue_root=queue_root, max_age=heartbeat_max_age)
    request_id = secrets.token_hex(16)
    if not REQUEST_ID_RE.match(request_id):
        raise MacCookieQueueError(
            'extract_failed: could not generate a cookie request id',
            code='extract_failed',
        )
    now = time.time()
    request = {
        'version': 1,
        'request_id': request_id,
        'provider': 'bilibili',
        'created_at': _utc_iso(now),
        'expires_at': _utc_iso(now + request_ttl),
    }
    request_json = json.dumps(request, ensure_ascii=False)
    try:
        _deliver_request(
            request_json,
            request_id=request_id,
            target=target,
            queue_root=queue_root,
        )
        deadline = time.monotonic() + wait_timeout
        command = _read_result_command(request_id, queue_root)
        while True:
            remaining = deadline - time.monotonic()
            if remaining < 0:
                remaining = 0
            proc = _run_ssh(
                command,
                target=target,
                timeout=max(1.0, min(SSH_TIMEOUT_SECONDS, remaining + 1.0)),
            )
            if proc.returncode == 0 and proc.stdout.strip():
                try:
                    payload = json.loads(proc.stdout)
                except Exception as exc:
                    raise _result_error(request_id, 'extract_failed') from exc
                return _validate_result(payload, request_id=request_id)
            if proc.returncode not in (0, 1):
                raise MacCookieQueueError(
                    'mac_unavailable: could not read the cookie result from Mac',
                    code='mac_unavailable',
                )
            if time.monotonic() >= deadline:
                raise MacCookieQueueError(
                    f'timeout: Mac cookie request timed out after {int(wait_timeout)}s',
                    code='timeout',
                )
            time.sleep(max(0.0, min(poll_interval, deadline - time.monotonic())))
    finally:
        _cleanup(request_id, target=target, queue_root=queue_root)


def fetch_bilibili_cookies(
    *,
    target: str = SSH_TARGET,
    queue_root: str = QUEUE_ROOT,
    wait_timeout: float = WAIT_TIMEOUT_SECONDS,
    heartbeat_max_age: float = HEARTBEAT_MAX_AGE_SECONDS,
    poll_interval: float = POLL_INTERVAL_SECONDS,
    request_ttl: int = REQUEST_TTL_SECONDS,
) -> list[dict]:
    """Request `.bilibili.com` cookies from the Mac watcher and return them in memory."""
    cookies, _earliest = fetch_bilibili_cookies_with_meta(
        target=target,
        queue_root=queue_root,
        wait_timeout=wait_timeout,
        heartbeat_max_age=heartbeat_max_age,
        poll_interval=poll_interval,
        request_ttl=request_ttl,
    )
    return cookies
