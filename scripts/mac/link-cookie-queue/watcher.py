#!/usr/bin/env python3
"""Mac GUI LaunchAgent watcher for the Bilibili cookie request queue.

Consumes request JSON files from ``inbox/``, extracts ``.bilibili.com`` Chrome
cookies in a bounded subprocess, and writes one result JSON file to
``outbox/``. Uses only the standard library plus ``browser_cookie3`` in the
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
from datetime import datetime, timezone
from pathlib import Path

BILIBILI_DOMAIN = ".bilibili.com"
LOGIN_KEYS = ("SESSDATA", "bili_jct", "DedeUserID")
MAX_COOKIE_BYTES = 7000
HARD_COOKIE_LIMIT = 8192
REQUEST_TTL_SECONDS = 60
OUTBOX_RETENTION_SECONDS = 300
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


def queue_root() -> Path:
    override = os.environ.get("Y_AGENT_LINK_COOKIE_QUEUE_ROOT")
    if override:
        return Path(override)
    return Path.home() / ".y-agent" / "link-cookie-queue"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _ensure_dirs(root: Path) -> None:
    os.umask(0o077)
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    for name in ("inbox", "processing", "outbox", "logs"):
        path = root / name
        path.mkdir(parents=True, exist_ok=True)
        os.chmod(path, 0o700)


def _atomic_write_json(path: Path, payload: dict) -> None:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _log(root: Path, message: str) -> None:
    line = f"{_iso(_utcnow())} {message}\n".encode("utf-8")
    fd = os.open(
        str(root / "logs" / "watcher.log"),
        os.O_WRONLY | os.O_CREAT | os.O_APPEND,
        0o600,
    )
    try:
        os.write(fd, line)
    finally:
        os.close(fd)


def _write_heartbeat(root: Path) -> None:
    now = time.time()
    _atomic_write_json(root / "heartbeat.json", {
        "updated_at": _iso(_utcnow()),
        "updated_at_unix": int(now),
        "pid": os.getpid(),
    })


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
        "finished_at": _iso(_utcnow()),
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
        "finished_at": _iso(_utcnow()),
    }


def _safe_unlink(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _write_result(root: Path, request_id: str, result: dict) -> None:
    _atomic_write_json(root / "outbox" / f"{request_id}.result.json", result)


def _parse_request(path: Path, now: datetime) -> tuple[str | None, str | None, str | None]:
    """Return (request_id, error_code, valid_id); error_code None means valid."""
    request_id = path.stem
    if not REQUEST_ID_RE.match(request_id):
        return None, "invalid_request", None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except Exception:
        return request_id, "invalid_request", request_id
    if not isinstance(payload, dict):
        return request_id, "invalid_request", request_id
    if payload.get("version") != 1 or payload.get("provider") != "bilibili":
        return request_id, "invalid_request", request_id
    if payload.get("request_id") != request_id:
        return request_id, "invalid_request", request_id
    expires_at = _parse_iso(payload.get("expires_at"))
    if expires_at is None:
        return request_id, "invalid_request", request_id
    if expires_at <= now:
        return request_id, "expired", request_id
    return request_id, None, request_id


def _handle_request(root: Path, path: Path, now: datetime | None = None) -> None:
    started = time.monotonic()
    now = now or _utcnow()
    name = path.name
    proc_path = root / "processing" / name
    request_id = path.stem if REQUEST_ID_RE.match(path.stem) else None
    if request_id is None:
        _safe_unlink(path)
        _log(root, "request=invalid_inbox_name status=failed error_code=invalid_request")
        return
    try:
        os.replace(path, proc_path)
    except FileNotFoundError:
        return
    try:
        out_path = root / "outbox" / f"{request_id}.result.json"
        if out_path.exists():
            _log(root, f"request={request_id} status=duplicate")
            return
        parsed_id, error_code, _valid = _parse_request(proc_path, now)
        if error_code is not None:
            result = _failed_result(request_id, error_code)
        else:
            extracted = _extract_cookies()
            if extracted["status"] == "ok":
                result = _ok_result(request_id, extracted)
            else:
                result = _failed_result(request_id, extracted["error_code"])
        _write_result(root, request_id, result)
        duration_ms = int((time.monotonic() - started) * 1000)
        if result["status"] == "ok":
            _log(
                root,
                f"request={request_id} status=ok count={result['count']} "
                f"bytes={result['bytes_utf8']} duration_ms={duration_ms}",
            )
        else:
            _log(
                root,
                f"request={request_id} status=failed error_code={result['error_code']} "
                f"duration_ms={duration_ms}",
            )
    except Exception:
        try:
            _write_result(root, request_id, _failed_result(request_id, "extract_failed"))
        except Exception:
            pass
        _log(root, f"request={request_id} status=failed error_code=extract_failed")
    finally:
        _safe_unlink(proc_path)


def _recover_processing(root: Path, now: datetime) -> None:
    processing = root / "processing"
    for path in sorted(processing.glob("*.json")):
        request_id = path.stem
        if not REQUEST_ID_RE.match(request_id):
            _safe_unlink(path)
            continue
        out_path = root / "outbox" / f"{request_id}.result.json"
        if out_path.exists():
            _safe_unlink(path)
            continue
        _parsed_id, error_code, _valid = _parse_request(path, now)
        if error_code is not None:
            _write_result(root, request_id, _failed_result(request_id, error_code))
            _safe_unlink(path)
            _log(root, f"request={request_id} status=failed error_code={error_code}")
            continue
        inbox_path = root / "inbox" / path.name
        try:
            os.replace(path, inbox_path)
        except OSError:
            _safe_unlink(path)


def _cleanup(root: Path, now_ts: float) -> None:
    for path in (root / "outbox").glob("*.json"):
        try:
            age = now_ts - path.stat().st_mtime
        except FileNotFoundError:
            continue
        if age > OUTBOX_RETENTION_SECONDS:
            _safe_unlink(path)
    for subdir in ("inbox", "outbox"):
        directory = root / subdir
        for path in directory.glob(".*.tmp"):
            try:
                age = now_ts - path.stat().st_mtime
            except FileNotFoundError:
                continue
            if age > OUTBOX_RETENTION_SECONDS:
                _safe_unlink(path)


def process_queue(root: Path | None = None) -> int:
    root = root or queue_root()
    _ensure_dirs(root)
    lock_path = root / "watcher.lock"
    lock_fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(lock_fd)
        return 0
    try:
        _write_heartbeat(root)
        now = _utcnow()
        _recover_processing(root, now)
        _cleanup(root, time.time())
        inbox = root / "inbox"
        for path in sorted(inbox.glob("*.json")):
            _handle_request(root, path, now)
        _write_heartbeat(root)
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
