"""Unverified routing hint extraction for the file relay (todo 5115).

Mirrors the legacy CloudFront ``file-origin-router`` function: the hints only
select the caller's registered default node. The node still verifies the JWT
or HMAC and enforces its default-node instance binding, so a forged or missing
hint can at worst route to the wrong node and be rejected there. Never log the
token, query string, or Authorization header.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from typing import Optional

_BEARER_RE = re.compile(
    r"^Bearer\s+([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]+)\.[A-Za-z0-9_-]+$"
)
_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_ASCII_USER_ID_RE = re.compile(r"[0-9]{1,18}")
_MAX_USER_ID = 2**63 - 1


def _user_id_from_value(value) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 0 < value <= _MAX_USER_ID else None
    if isinstance(value, str) and _ASCII_USER_ID_RE.fullmatch(value):
        parsed = int(value)
        return parsed if 0 < parsed <= _MAX_USER_ID else None
    return None


def _decode_payload(segment: str) -> Optional[dict]:
    if not segment or not _B64URL_RE.fullmatch(segment):
        return None
    try:
        padded = segment + "=" * (-len(segment) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except (binascii.Error, ValueError, UnicodeError):
        return None
    return payload if isinstance(payload, dict) else None


def user_id_from_authorization(value: Optional[str]) -> Optional[int]:
    if not isinstance(value, str):
        return None
    match = _BEARER_RE.match(value.strip())
    if not match:
        return None
    payload = _decode_payload(match.group(2))
    return _user_id_from_value(payload.get("user_id")) if payload else None


def user_id_from_token(value: Optional[str]) -> Optional[int]:
    if not isinstance(value, str):
        return None
    dot = value.find(".")
    if dot <= 0:
        return None
    payload = _decode_payload(value[:dot])
    return _user_id_from_value(payload.get("user")) if payload else None


def extract_user_id(headers, query_params) -> Optional[int]:
    """Return the routing user id: Bearer JWT > ``t`` token > query ``user``."""
    user_id = user_id_from_authorization(headers.get("authorization"))
    if user_id is not None:
        return user_id
    user_id = user_id_from_token(query_params.get("t"))
    if user_id is not None:
        return user_id
    return _user_id_from_value(query_params.get("user"))
