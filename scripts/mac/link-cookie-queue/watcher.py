#!/usr/bin/env python3
"""Mac GUI LaunchAgent watcher for Bilibili cookie requests.

Polls the authenticated y-agent API for a pending cookie request, extracts
``.bilibili.com`` Chrome cookies in a bounded subprocess, and posts the result
back to the API. Uses only the standard library plus ``browser_cookie3`` in the
extraction child. Never logs cookie names, values, or raw child output.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BILIBILI_DOMAIN = ".bilibili.com"
LOGIN_KEYS = ("SESSDATA", "bili_jct", "DedeUserID")
MAX_COOKIE_BYTES = 7000
HARD_COOKIE_LIMIT = 8192
EXTRACT_TIMEOUT_SECONDS = 10
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
KNOWN_ERROR_CODES = (
    "keychain_unavailable",
    "login_cookie_missing",
    "cookie_missing",
    "cookie_too_large",
    "invalid_request",
    "expired",
    "timeout",
    "extract_failed",
)
HTTP_TIMEOUT_SECONDS = 15
# Cloudflare in front of the API rejects Python-urllib's default User-Agent.
API_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120 Safari/537.36"
)


def queue_root() -> Path:
    override = os.environ.get("Y_AGENT_LINK_COOKIE_QUEUE_ROOT")
    if override:
        return Path(override)
    return Path.home() / ".y-agent" / "link-cookie-queue"


def _auth_path() -> Path:
    home = os.environ.get("Y_AGENT_HOME")
    base = Path(home) if home else Path.home() / ".y-agent"
    return base / "auth.json"


def _load_api_auth() -> tuple[str, str]:
    override = os.environ.get("Y_AGENT_LINK_COOKIE_API_URL")
    async_path = _auth_path()
    try:
        with open(async_path, "r", encoding="utf-8") as handle:
            auth = json.load(handle)
    except Exception:
        raise RuntimeError("auth.json unavailable")
    token = auth.get("token") if isinstance(auth, dict) else None
    if not isinstance(token, str) or not token:
        raise RuntimeError("auth token unavailable")
    base = override or (auth.get("web_url") if isinstance(auth, dict) else None) or "https://yovy.app"
    return str(base).rstrip("/"), token


def _api_request(method: str, path: str, token: str, payload: dict | None = None) -> dict:
    base, _ = _load_api_auth()
    data = None
    headers = {
        "Authorization": f"Bearer {token}",
        "User-Agent": API_USER_AGENT,
        "Accept": "application/json",
    }
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        f"{base}{path}", data=data, headers=headers, method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            body = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"api HTTP {exc.code}") from None
    except Exception as exc:
        raise RuntimeError(f"api error {type(exc).__name__}") from None
    try:
        parsed = json.loads(body)
    except Exception:
        raise RuntimeError("api non-JSON response") from None
    if not isinstance(parsed, dict):
        raise RuntimeError("api malformed response")
    return parsed


def _log(root: Path, message: str) -> None:
    line = (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) + " " + message + "\n").encode("utf-8")
    os.makedirs(root / "logs", mode=0o700, exist_ok=True)
    fd = os.open(
        str(root / "logs" / "watcher.log"),
        os.O_WRONLY | os.O_CREAT | os.O_APPEND,
        0o600,
    )
    try:
        os.write(fd, line)
    finally:
        os.close(fd)


def _emit(payload: dict) -> int:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False))
    sys.stdout.flush()
    return 0


def _extract_child() -> int:
    """Run in the bounded child process; prints one JSON line to stdout."""
    try:
        import browser_cookie3
    except Exception:
        return _emit({"status": "failed", "error_code": "extract_failed"})
    try:
        jar = browser_cookie3.chrome(domain_name=BILIBILI_DOMAIN)
        raw = list(jar)
    except Exception:
        return _emit({"status": "failed", "error_code": "keychain_unavailable"})

    cookies: list[dict] = []
    earliest_expiry = None
    for cookie in raw:
        if getattr(cookie, "domain", None) != BILIBILI_DOMAIN:
            continue
        name = getattr(cookie, "name", None)
        value = getattr(cookie, "value", None)
        if not name or not value:
            continue
        cookies.append({"key": name, "value": value})
        expires = getattr(cookie, "expires", None)
        if isinstance(expires, (int, float)) and expires > 0:
            earliest_expiry = expires if earliest_expiry is None else min(earliest_expiry, expires)

    if not cookies:
        return _emit({"status": "failed", "error_code": "cookie_missing"})
    names = {item["key"] for item in cookies}
    if not set(LOGIN_KEYS).issubset(names):
        return _emit({"status": "failed", "error_code": "login_cookie_missing"})
    bytes_utf8 = len(json.dumps(cookies, ensure_ascii=False).encode("utf-8"))
    if bytes_utf8 > MAX_COOKIE_BYTES or bytes_utf8 > HARD_COOKIE_LIMIT:
        return _emit({
            "status": "failed",
            "error_code": "cookie_too_large",
            "bytes_utf8": bytes_utf8,
        })
    return _emit({
        "status": "ok",
        "cookies": cookies,
        "bytes_utf8": bytes_utf8,
        "earliest_expiry_unix": int(earliest_expiry) if earliest_expiry else None,
    })


def _extract_cookies() -> dict:
    try:
        proc = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--extract"],
            capture_output=True,
            text=True,
            timeout=EXTRACT_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return {"status": "failed", "error_code": "timeout"}
    except Exception:
        return {"status": "failed", "error_code": "extract_failed"}
    if proc.returncode != 0:
        return {"status": "failed", "error_code": "extract_failed"}
    try:
        data = json.loads(proc.stdout.strip())
    except Exception:
        return {"status": "failed", "error_code": "extract_failed"}
    if not isinstance(data, dict) or data.get("status") not in ("ok", "failed"):
        return {"status": "failed", "error_code": "extract_failed"}
    if data["status"] == "failed":
        code = data.get("error_code")
        if code not in KNOWN_ERROR_CODES:
            code = "extract_failed"
        return {"status": "failed", "error_code": code}
    return _validate_extracted(data)


def _validate_extracted(data: dict) -> dict:
    cookies = data.get("cookies")
    if not isinstance(cookies, list) or not cookies:
        return {"status": "failed", "error_code": "cookie_missing"}
    cleaned: list[dict] = []
    for item in cookies:
        if not isinstance(item, dict):
            return {"status": "failed", "error_code": "extract_failed"}
        key = item.get("key")
        value = item.get("value")
        if not isinstance(key, str) or not isinstance(value, str) or not key or not value:
            return {"status": "failed", "error_code": "extract_failed"}
        cleaned.append({"key": key, "value": value})
    names = {item["key"] for item in cleaned}
    if not set(LOGIN_KEYS).issubset(names):
        return {"status": "failed", "error_code": "login_cookie_missing"}
    bytes_utf8 = len(json.dumps(cleaned, ensure_ascii=False).encode("utf-8"))
    if bytes_utf8 > MAX_COOKIE_BYTES or bytes_utf8 > HARD_COOKIE_LIMIT:
        return {"status": "failed", "error_code": "cookie_too_large"}
    expiry = data.get("earliest_expiry_unix")
    if not isinstance(expiry, (int, float)):
        expiry = None
    return {
        "status": "ok",
        "cookies": cleaned,
        "bytes_utf8": bytes_utf8,
        "earliest_expiry_unix": int(expiry) if expiry else None,
    }


def _failed_result(request_id: str, error_code: str) -> dict:
    if error_code not in KNOWN_ERROR_CODES:
        error_code = "extract_failed"
    return {
        "version": 1,
        "request_id": request_id,
        "status": "failed",
        "error_code": error_code,
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def _ok_result(request_id: str, data: dict) -> dict:
    cookies = data["cookies"]
    return {
        "version": 1,
        "request_id": request_id,
        "status": "ok",
        "provider": "bilibili",
        "cookies": cookies,
        "count": len(cookies),
        "bytes_utf8": data["bytes_utf8"],
        "login_keys_present": True,
        "earliest_expiry_unix": data.get("earliest_expiry_unix"),
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def _handle_pending(root: Path, request_data: object) -> None:
    if not isinstance(request_data, dict):
        _log(root, "request=invalid status=failed error_code=invalid_request")
        return
    request_id = request_data.get("request_id")
    if not isinstance(request_id, str) or not REQUEST_ID_RE.match(request_id):
        _log(root, "request=invalid status=failed error_code=invalid_request")
        return
    if request_data.get("provider") != "bilibili":
        _log(root, f"request={request_id} status=failed error_code=invalid_request")
        try:
            base, token = _load_api_auth()
            payload = _failed_result(request_id, "invalid_request")
            _api_request("POST", f"/api/link/cookies/requests/{request_id}/result", token, payload)
        except Exception:
            pass
        return
    started = time.monotonic()
    extracted = _extract_cookies()
    if extracted["status"] == "ok":
        payload = _ok_result(request_id, extracted)
    else:
        payload = _failed_result(request_id, extracted["error_code"])
    duration_ms = int((time.monotonic() - started) * 1000)
    try:
        base, token = _load_api_auth()
        _api_request("POST", f"/api/link/cookies/requests/{request_id}/result", token, payload)
    except Exception as exc:
        _log(root, f"request={request_id} status=failed error_code=post_failed detail={exc} duration_ms={duration_ms}")
        return
    if payload["status"] == "ok":
        _log(
            root,
            f"request={request_id} status=ok count={payload['count']} "
            f"bytes={payload['bytes_utf8']} duration_ms={duration_ms}",
        )
    else:
        _log(
            root,
            f"request={request_id} status=failed error_code={payload['error_code']} "
            f"duration_ms={duration_ms}",
        )


def process_queue(root: Path | None = None) -> int:
    root = root or queue_root()
    os.umask(0o077)
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    os.makedirs(root / "logs", mode=0o700, exist_ok=True)
    lock_path = root / "watcher.lock"
    lock_fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(lock_fd)
        return 0
    try:
        try:
            base, token = _load_api_auth()
            data = _api_request("GET", "/api/link/cookies/pending", token)
        except Exception as exc:
            _log(root, f"poll status=failed detail={exc}")
            return 1
        request_data = data.get("request")
        if request_data is not None:
            _handle_pending(root, request_data)
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)
    return 0


def main(argv: list[str] | None = None) -> int:
    os.umask(0o077)
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--extract" in argv:
        return _extract_child()
    return process_queue()


if __name__ == "__main__":
    sys.exit(main())
