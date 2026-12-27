"""Control-plane authentication for the file relay (todo 5124).

The relay verifies the caller credential before forwarding to a node: bearer
or query JWT for regular file routes, an HMAC photo token or signed photo
request for photo routes, and an HMAC upload token for the signed upload
content route. Each path also checks user admission and returns the verified
user/instance binding (plus the verified photo/upload payload) so the relay
can sign one internal request context for the node.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, Optional

import jwt
from starlette.concurrency import run_in_threadpool

from storage.service import photo_store
from storage.service import upload_job as uploads
from storage.service.user_access import request_admitted

JWT_ALGORITHM = "HS256"

PHOTO_UPLOAD_PATH = "/api/module/file/photo/upload"
PHOTO_OBJECT_PATH = "/api/module/file/photo/object"
PHOTO_SIGNED_PATHS = frozenset(
    {
        "/api/module/file/photo/pins",
        "/api/module/file/photo/verify-pin",
        "/api/module/file/photo/delete",
    }
)
UPLOAD_CONTENT_PATH = "/api/module/file/upload/content"
RENAME_PATH = "/api/module/file/rename"
DELETE_PATH = "/api/module/file/delete"

_PHOTO_ERROR_STATUS = {
    "invalid": 400,
    "not_found": 404,
    "conflict": 409,
    "forbidden": 403,
    "unavailable": 503,
}


class RelayAuthError(Exception):
    def __init__(self, status_code: int, detail: Any, *, content: Optional[dict] = None):
        super().__init__(str(detail))
        self.status_code = status_code
        self.detail = detail
        self.content = content

    def response_content(self) -> dict:
        return self.content if self.content is not None else {"detail": self.detail}


@dataclass(frozen=True)
class RelayAuth:
    user_id: int
    email: str = ""
    instance: Optional[str] = None
    photo: Optional[dict[str, Any]] = None
    upload: Optional[dict[str, Any]] = None


def _photo_auth_error(exc: photo_store.PhotoStoreError) -> RelayAuthError:
    status = _PHOTO_ERROR_STATUS.get(exc.code, 500)
    return RelayAuthError(status, {"code": exc.code, "message": str(exc)})


async def _check_admitted(user_id: int, email: str) -> None:
    try:
        decision = await run_in_threadpool(request_admitted, user_id, email)
    except Exception:
        decision = {"admitted": False, "state": "required"}
    if decision.get("admitted"):
        return
    state = decision.get("state") if decision.get("state") in {"pending", "required"} else "required"
    raise RelayAuthError(
        403,
        "Access not approved.",
        content={"detail": "Access not approved.", "code": "access_not_approved", "state": state},
    )


def _jwt_token(request) -> Optional[str]:
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        return auth_header[7:]
    return request.query_params.get("token")


def _authenticate_jwt(request) -> tuple[int, str]:
    token = _jwt_token(request)
    if not token:
        raise RelayAuthError(401, "Missing or invalid Authorization header")
    secret = (os.environ.get("JWT_SECRET_KEY") or "").strip()
    if not secret:
        raise RelayAuthError(503, "File relay authentication is unavailable")
    try:
        payload = jwt.decode(token, secret, algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise RelayAuthError(401, "Token expired") from None
    except jwt.InvalidTokenError:
        raise RelayAuthError(401, "Invalid token") from None
    user_id = payload.get("user_id")
    if type(user_id) is not int or user_id <= 0:
        raise RelayAuthError(401, "Invalid token")
    email = payload.get("email") or ""
    if not isinstance(email, str):
        email = ""
    return user_id, email


def _authenticate_photo_token(request, *, op: str) -> dict[str, Any]:
    token = request.query_params.get("t")
    try:
        payload = photo_store.verify_photo_token(token, op=op)
    except photo_store.PhotoStoreError as exc:
        raise _photo_auth_error(exc) from None
    return payload


def _authenticate_photo_signed(request, *, path: str, body: bytes) -> dict[str, Any]:
    try:
        photo_store.verify_photo_request(request.method, path, body, request.headers)
    except photo_store.PhotoStoreError as exc:
        raise _photo_auth_error(exc) from None
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise RelayAuthError(
            400, {"code": "invalid", "message": "Invalid photo request."}
        ) from None
    if not isinstance(data, dict):
        raise RelayAuthError(
            400, {"code": "invalid", "message": "Invalid photo request."}
        )
    return data


def _positive_user(value: Any, *, detail: str, status_code: int = 403) -> int:
    if type(value) is not int or value <= 0:
        raise RelayAuthError(status_code, detail)
    return value


def _upload_error(exc: uploads.UploadError) -> RelayAuthError:
    return RelayAuthError(exc.status_code, str(exc))


async def authenticate(request, *, path: str, body: Optional[bytes]) -> RelayAuth:
    """Verify the route credential and admission; return the relay binding."""
    method = request.method.upper()

    if method == "POST" and path == PHOTO_UPLOAD_PATH:
        payload = _authenticate_photo_token(request, op="upload")
        user_id = _positive_user(payload.get("user"), detail="The photo signature is invalid.")
        await _check_admitted(user_id, "")
        return RelayAuth(user_id=user_id, photo=payload)

    if method in {"GET", "HEAD"} and path == PHOTO_OBJECT_PATH:
        payload = _authenticate_photo_token(request, op="get")
        user_id = _positive_user(payload.get("user"), detail="The photo signature is invalid.")
        await _check_admitted(user_id, "")
        return RelayAuth(user_id=user_id, photo=payload)

    if method == "POST" and path in PHOTO_SIGNED_PATHS:
        if body is None:
            raise RelayAuthError(400, {"code": "invalid", "message": "Invalid photo request."})
        data = _authenticate_photo_signed(request, path=path, body=body)
        user_id = _positive_user(data.get("user"), detail="The photo signature is invalid.")
        await _check_admitted(user_id, "")
        return RelayAuth(user_id=user_id)

    if method == "POST" and path == UPLOAD_CONTENT_PATH:
        token = request.query_params.get("t")
        try:
            payload = uploads.verify_upload_token(token, route="file")
        except uploads.UploadError as exc:
            raise _upload_error(exc) from None
        user_id = _positive_user(
            payload.get("user"), detail="The upload authorization is invalid."
        )
        instance = payload.get("instance")
        if not isinstance(instance, str) or not instance.strip():
            raise RelayAuthError(403, "The upload authorization is invalid.")
        await _check_admitted(user_id, "")
        return RelayAuth(user_id=user_id, instance=instance, upload=payload)

    user_id, email = _authenticate_jwt(request)
    await _check_admitted(user_id, email)
    return RelayAuth(user_id=user_id, email=email)
