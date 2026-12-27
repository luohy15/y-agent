"""Signed internal request context for the file relay and node file service.

The control-plane file relay verifies the caller credential (JWT, photo token,
signed photo request, or upload token), checks admission, binds the user's
default EC2 node, and signs one short-lived context. The node file service
verifies that context together with its local instance id, so a tenant node
needs no database credentials and no JWT secret (todo 5124).

The secret comes from ``Y_AGENT_FILE_SERVICE_SIGNING_SECRET``. Developer nodes
that keep direct database access may fall back to ``JWT_SECRET_KEY``, matching
the control plane's fallback when the dedicated secret is not configured.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import time
from typing import Any, Optional

FILE_CONTEXT_HEADER = "X-Y-Agent-File-Context"
UPLOAD_RESULT_HEADER = "X-Y-Agent-Upload-Result"
FILE_SERVICE_HEADER_PREFIX = "x-y-agent-"
CONTEXT_VERSION = 1
CONTEXT_TTL_SECONDS = 60


class FileContextError(Exception):
    def __init__(self, detail: str, status_code: int = 401):
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


def signing_secret() -> str:
    secret = (
        os.environ.get("Y_AGENT_FILE_SERVICE_SIGNING_SECRET")
        or os.environ.get("JWT_SECRET_KEY")
        or ""
    ).strip()
    if not secret:
        raise FileContextError("File service signing secret is not configured", 503)
    return secret


def _signing_key() -> bytes:
    return hmac.new(
        signing_secret().encode("utf-8"),
        b"y-agent-file-service-context-v1",
        hashlib.sha256,
    ).digest()


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64url_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def sign_file_context(
    payload: dict[str, Any],
    *,
    ttl_seconds: int = CONTEXT_TTL_SECONDS,
    now: Optional[int] = None,
) -> str:
    current = int(time.time()) if now is None else int(now)
    body = dict(payload)
    body["v"] = CONTEXT_VERSION
    body["iat"] = current
    body["exp"] = current + ttl_seconds
    raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    encoded = _b64url(raw)
    signature = hmac.new(
        _signing_key(), b"context:" + encoded.encode("ascii"), hashlib.sha256
    ).digest()
    return f"{encoded}.{_b64url(signature)}"


def verify_file_context(
    token: str,
    *,
    method: str,
    path: str,
    local_instance: str,
    now: Optional[int] = None,
) -> dict[str, Any]:
    if not isinstance(token, str) or token.count(".") != 1:
        raise FileContextError("Invalid internal file context", 401)
    encoded, provided = token.split(".", 1)
    try:
        expected = hmac.new(
            _signing_key(), b"context:" + encoded.encode("ascii"), hashlib.sha256
        ).digest()
        provided_bytes = _b64url_decode(provided)
    except FileContextError:
        raise
    except (ValueError, binascii.Error, UnicodeError) as exc:
        raise FileContextError("Invalid internal file context", 401) from exc
    if not hmac.compare_digest(expected, provided_bytes):
        raise FileContextError("Invalid internal file context", 401)
    try:
        payload = json.loads(_b64url_decode(encoded).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
        raise FileContextError("Invalid internal file context", 401) from exc
    if not isinstance(payload, dict) or payload.get("v") != CONTEXT_VERSION:
        raise FileContextError("Invalid internal file context", 401)
    expires = payload.get("exp")
    current = int(time.time()) if now is None else int(now)
    if type(expires) is not int or expires <= current:
        raise FileContextError("Internal file context has expired", 401)
    user_id = payload.get("user")
    if type(user_id) is not int or user_id <= 0:
        raise FileContextError("Invalid internal file context", 401)
    if not isinstance(payload.get("instance"), str) or not payload["instance"]:
        raise FileContextError("Invalid internal file context", 401)
    if payload.get("method") != method.upper() or payload.get("path") != path:
        raise FileContextError("Internal file context does not match the request", 401)
    if local_instance and payload["instance"] != local_instance:
        raise FileContextError("Internal file context is for another node", 403)
    return payload
