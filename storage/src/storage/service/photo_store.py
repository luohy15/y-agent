"""Owner-bound private photo object store (todo 3838, host H1; todo 5103).

Callers pass an owner id plus an opaque id and a closed variant. The store root,
key and URL are never caller input. Objects and pins live on the default node's
local filesystem and are served by the EC2 file service through short-lived
HMAC-signed routes: presigned POST pins checksum and exact length for 300
seconds, completion verifies size and checksum locally and pins the object, GET
signs the pinned version only (with an optional attachment disposition), and
delete removes the photo directory idempotently.

The configured maintainer is required even when a module's dispatch scope is
authenticated. Owner-facing calls reach the default node's file service over
its public origin and wake the node first when it is hibernating.
"""

from __future__ import annotations

import base64
import binascii
import fcntl
import hashlib
import hmac
import json
import os
import shutil
import stat
import tempfile
import time
import unicodedata
import urllib.parse
import uuid
from contextlib import contextmanager
from typing import Any, Iterator, Optional

from loguru import logger

PHOTO_VARIANTS = ("original", "thumb", "display")
PHOTO_DERIVED_VARIANTS = ("thumb", "display")
PHOTO_MAX_BYTES = 200_000_000
PHOTO_URL_TTL_SECONDS = 300
PHOTO_URL_BATCH_MAX = 100
PHOTO_WAKE_TIMEOUT_SECONDS = 110.0
_PIN_MAX = 1024
_FILENAME_MAX_BYTES = 255
_OWNER_MAX_BYTES = 200
_REQUEST_SKEW_SECONDS = 300
_STORE_PREFIX = "photos"

_PHOTO_UPLOAD_PATH = "/api/module/file/photo/upload"
_PHOTO_OBJECT_PATH = "/api/module/file/photo/object"
_PHOTO_PINS_PATH = "/api/module/file/photo/pins"
_PHOTO_VERIFY_PIN_PATH = "/api/module/file/photo/verify-pin"
_PHOTO_DELETE_PATH = "/api/module/file/photo/delete"
_RETRYABLE_STATUSES = (502, 503, 504)


class PhotoStoreError(Exception):
    def __init__(self, message: str, code: str = "invalid"):
        super().__init__(message)
        self.code = code


def store_root() -> str:
    raw = (os.environ.get("Y_AGENT_PHOTO_STORE_DIR") or "").strip()
    if raw:
        base = os.path.expanduser(raw)
    else:
        home = os.environ.get("Y_AGENT_HOME") or "/Users/roy/luohy15"
        base = os.path.join(os.path.expanduser(home), "assets", "photo-store")
    return os.path.realpath(base)


def public_base_url() -> str:
    raw = (
        os.environ.get("Y_AGENT_PHOTO_URL_BASE")
        or os.environ.get("Y_AGENT_WEB_URL")
        or ""
    ).strip()
    if not raw:
        domain = (os.environ.get("DOMAIN_NAME") or "").strip()
        raw = f"https://{domain}" if domain else "https://yovy.app"
    return raw.rstrip("/")


def _signing_key() -> bytes:
    secret = (
        os.environ.get("Y_AGENT_PHOTO_SIGNING_SECRET")
        or os.environ.get("JWT_SECRET_KEY")
        or ""
    ).strip()
    if not secret:
        raise PhotoStoreError("Photo storage is unavailable.", "unavailable")
    return hmac.new(
        secret.encode("utf-8"), b"y-agent-photo-object-v1", hashlib.sha256
    ).digest()


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64url_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def sign_photo_token(
    payload: dict[str, Any],
    *,
    ttl_seconds: int = PHOTO_URL_TTL_SECONDS,
    now: Optional[int] = None,
) -> str:
    body = dict(payload)
    current = int(time.time()) if now is None else int(now)
    body["exp"] = current + ttl_seconds
    raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    encoded = _b64url(raw)
    signature = hmac.new(
        _signing_key(), b"token:" + encoded.encode("ascii"), hashlib.sha256
    ).digest()
    return f"{encoded}.{_b64url(signature)}"


def verify_photo_token(token: str, *, op: str, now: Optional[int] = None) -> dict[str, Any]:
    if not isinstance(token, str) or token.count(".") != 1:
        raise PhotoStoreError("The photo signature is invalid.", "forbidden")
    encoded, provided = token.split(".", 1)
    try:
        expected = hmac.new(
            _signing_key(), b"token:" + encoded.encode("ascii"), hashlib.sha256
        ).digest()
        provided_bytes = _b64url_decode(provided)
    except (PhotoStoreError, ValueError, binascii.Error, UnicodeError) as exc:
        raise PhotoStoreError("The photo signature is invalid.", "forbidden") from exc
    if not hmac.compare_digest(expected, provided_bytes):
        raise PhotoStoreError("The photo signature is invalid.", "forbidden")
    try:
        payload = json.loads(_b64url_decode(encoded).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
        raise PhotoStoreError("The photo signature is invalid.", "forbidden") from exc
    if not isinstance(payload, dict) or payload.get("op") != op:
        raise PhotoStoreError("The photo signature is invalid.", "forbidden")
    expires = payload.get("exp")
    current = int(time.time()) if now is None else int(now)
    if type(expires) is not int:
        raise PhotoStoreError("The photo signature is invalid.", "forbidden")
    if expires <= current:
        raise PhotoStoreError("The photo signature has expired.", "forbidden")
    return payload


def sign_photo_request(
    method: str, path: str, body: bytes = b"", *, now: Optional[int] = None
) -> dict[str, str]:
    timestamp = str(int(time.time()) if now is None else int(now))
    digest = hashlib.sha256(body).hexdigest()
    message = f"{method.upper()}\n{path}\n{timestamp}\n{digest}".encode()
    signature = hmac.new(
        _signing_key(), b"request:" + message, hashlib.sha256
    ).hexdigest()
    return {"X-Photo-Timestamp": timestamp, "X-Photo-Signature": signature}


def verify_photo_request(
    method: str,
    path: str,
    body: bytes,
    headers,
    *,
    now: Optional[int] = None,
) -> None:
    timestamp = headers.get("X-Photo-Timestamp") or headers.get("x-photo-timestamp") or ""
    provided = headers.get("X-Photo-Signature") or headers.get("x-photo-signature") or ""
    try:
        timestamp_value = int(timestamp)
    except (TypeError, ValueError) as exc:
        raise PhotoStoreError("The photo signature is invalid.", "forbidden") from exc
    current = int(time.time()) if now is None else int(now)
    if abs(current - timestamp_value) > _REQUEST_SKEW_SECONDS:
        raise PhotoStoreError("The photo signature has expired.", "forbidden")
    digest = hashlib.sha256(body).hexdigest()
    message = f"{method.upper()}\n{path}\n{timestamp}\n{digest}".encode()
    expected = hmac.new(
        _signing_key(), b"request:" + message, hashlib.sha256
    ).hexdigest()
    if not isinstance(provided, str) or not hmac.compare_digest(expected, provided):
        raise PhotoStoreError("The photo signature is invalid.", "forbidden")


def validate_owner_segment(public_user_id: Any) -> str:
    if (
        not isinstance(public_user_id, str)
        or not public_user_id
        or public_user_id in {".", ".."}
        or ".." in public_user_id
        or len(public_user_id.encode("utf-8")) > _OWNER_MAX_BYTES
        or any(char in public_user_id for char in ("/", "\\", "\0"))
        or any(char < " " or char == "\x7f" for char in public_user_id)
    ):
        raise PhotoStoreError("The photo owner is not valid.", "forbidden")
    return public_user_id


def validate_object_id(value: str) -> str:
    try:
        if str(uuid.UUID(value)) != value:
            raise ValueError()
    except (ValueError, TypeError, AttributeError) as e:
        raise PhotoStoreError("The photo id must be a canonical UUID.") from e
    return value


def validate_variant(variant: str, *, derived: bool = False) -> str:
    allowed = PHOTO_DERIVED_VARIANTS if derived else PHOTO_VARIANTS
    if variant not in allowed:
        raise PhotoStoreError("The photo variant is not allowed.")
    return variant


def validate_byte_count(byte_count) -> int:
    if type(byte_count) is not int or not 0 <= byte_count <= PHOTO_MAX_BYTES:
        raise PhotoStoreError(
            "Each file must be no larger than 200 MB (200,000,000 bytes)."
        )
    return byte_count


def validate_sha256_b64(checksum: str) -> str:
    try:
        digest = base64.b64decode(checksum, validate=True)
        if len(digest) != 32 or base64.b64encode(digest).decode("ascii") != checksum:
            raise ValueError()
    except (ValueError, TypeError, binascii.Error) as e:
        raise PhotoStoreError("The file checksum must be a Base64 SHA-256 digest.") from e
    return checksum


def validate_filename(filename: str) -> str:
    if (
        not filename
        or filename in {".", ".."}
        or any(char in filename for char in "/\\\0")
        or len(filename.encode("utf-8")) > 255
    ):
        raise PhotoStoreError("Choose a filename without separators and no longer than 255 bytes.")
    return filename


def validate_file_mtime(file_mtime: str) -> str:
    if not isinstance(file_mtime, str) or not file_mtime or len(file_mtime) > 64 or "\0" in file_mtime:
        raise PhotoStoreError("The file modified time must be an untrusted transfer fact.")
    return file_mtime


def _validate_user_id(user_id: Any) -> int:
    if type(user_id) is not int or user_id <= 0:
        raise PhotoStoreError("Photo storage is unavailable.", "unavailable")
    return user_id


def _require_owner(user_id: int) -> str:
    from storage.service.user import get_live_public_user_id, get_module_maintainer_user_id

    maintainer = get_module_maintainer_user_id()
    if maintainer is None or maintainer != user_id:
        raise PhotoStoreError(
            "Photo storage is restricted to the configured maintainer.", "forbidden"
        )
    public = get_live_public_user_id(user_id)
    if not isinstance(public, str) or not public or "/" in public or "\\" in public or ".." in public:
        raise PhotoStoreError("The photo owner was not found.", "forbidden")
    return public


def object_key(public_user_id: str, object_id: str, variant: str) -> str:
    return f"{_STORE_PREFIX}/{public_user_id}/{object_id}/{variant}"


def pin_key(public_user_id: str, object_id: str, variant: str) -> str:
    return f"{_STORE_PREFIX}/{public_user_id}/{object_id}/{variant}.pin"


def object_path(
    public_user_id: str, object_id: str, variant: str, *, pin: bool = False
) -> str:
    owner = validate_owner_segment(public_user_id)
    object_id = validate_object_id(object_id)
    variant = validate_variant(variant)
    root = store_root()
    name = f"{variant}.pin" if pin else variant
    target = os.path.join(root, _STORE_PREFIX, owner, object_id, name)
    if os.path.commonpath([os.path.abspath(target), root]) != root:
        raise PhotoStoreError("The photo path is not allowed.", "forbidden")
    parent = os.path.realpath(os.path.dirname(target))
    if os.path.commonpath([parent, root]) != root:
        raise PhotoStoreError("The photo path is not allowed.", "forbidden")
    if os.path.islink(target):
        raise PhotoStoreError("The photo path is not allowed.", "forbidden")
    return target


@contextmanager
def _store_lock() -> Iterator[None]:
    root = store_root()
    try:
        os.makedirs(root, mode=0o700, exist_ok=True)
        fd = os.open(os.path.join(root, ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        raise PhotoStoreError("Photo storage is unavailable.", "unavailable") from exc
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _read_pin_path(path: str) -> Optional[str]:
    try:
        with open(path, "rb") as fh:
            data = fh.read(_PIN_MAX + 1)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        raise PhotoStoreError("The photo pin is unreadable.", "unavailable") from exc
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        text = ""
    if not text or len(text) > _PIN_MAX or any(char.isspace() or not char.isprintable() for char in text):
        raise PhotoStoreError("The photo pin is unreadable.", "unavailable")
    return text


def _write_pin_path(path: str, version_id: str) -> str:
    existing = _read_pin_path(path)
    if existing is not None:
        if existing != version_id:
            raise PhotoStoreError("A ready photo cannot be overwritten.", "conflict")
        return existing
    parent = os.path.dirname(path)
    try:
        os.makedirs(parent, mode=0o700, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".pin-", dir=parent)
    except OSError as exc:
        raise PhotoStoreError("Photo storage is unavailable.", "unavailable") from exc
    try:
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(version_id.encode("ascii"))
            os.chmod(temporary, 0o600)
            try:
                os.link(temporary, path)
            except FileExistsError:
                raced = _read_pin_path(path)
                if raced == version_id:
                    return raced
                raise PhotoStoreError(
                    "A ready photo cannot be overwritten.", "conflict"
                ) from None
        except OSError as exc:
            raise PhotoStoreError("Photo storage is unavailable.", "unavailable") from exc
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
    return version_id


def read_pin_local(public_user_id: str, object_id: str, variant: str) -> Optional[str]:
    return _read_pin_path(object_path(public_user_id, object_id, variant, pin=True))


def read_pins_local(
    public_user_id: str, items: list[tuple[str, str]]
) -> list[Optional[str]]:
    owner = validate_owner_segment(public_user_id)
    if not isinstance(items, list) or len(items) > PHOTO_URL_BATCH_MAX:
        raise PhotoStoreError("Photo ids must be a list of at most 100.")
    pins: list[Optional[str]] = []
    for photo_id, variant in items:
        photo_id = validate_object_id(photo_id)
        variant = validate_variant(variant)
        pins.append(_read_pin_path(object_path(owner, photo_id, variant, pin=True)))
    return pins


def write_uploaded_object_local(
    public_user_id: str,
    object_id: str,
    variant: str,
    stream,
    *,
    sha256_b64: str,
    byte_count: int,
) -> None:
    owner = validate_owner_segment(public_user_id)
    object_id = validate_object_id(object_id)
    variant = validate_variant(variant)
    checksum = validate_sha256_b64(sha256_b64)
    size = validate_byte_count(byte_count)
    target = object_path(owner, object_id, variant)
    pin = object_path(owner, object_id, variant, pin=True)
    mismatch = PhotoStoreError(
        "The uploaded object did not match the declared size and checksum."
    )
    with _store_lock():
        if _read_pin_path(pin) is not None:
            raise PhotoStoreError("A ready photo cannot be overwritten.", "conflict")
        parent = os.path.dirname(target)
        try:
            os.makedirs(parent, mode=0o700, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix=".upload-", dir=parent)
        except OSError as exc:
            raise PhotoStoreError("Photo storage is unavailable.", "unavailable") from exc
        try:
            digest = hashlib.sha256()
            total = 0
            with os.fdopen(fd, "wb") as out:
                while True:
                    chunk = stream.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > size:
                        raise mismatch
                    digest.update(chunk)
                    out.write(chunk)
            if total != size or base64.b64encode(digest.digest()).decode("ascii") != checksum:
                raise mismatch
            if _read_pin_path(pin) is not None:
                raise PhotoStoreError("A ready photo cannot be overwritten.", "conflict")
            os.chmod(temporary, 0o600)
            os.replace(temporary, target)
        except PhotoStoreError:
            raise
        except OSError as exc:
            raise PhotoStoreError("Photo storage is unavailable.", "unavailable") from exc
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass


def verify_and_pin_local(
    public_user_id: str,
    object_id: str,
    variant: str = "original",
    *,
    sha256_b64: str,
    byte_count: int,
) -> dict[str, Any]:
    owner = validate_owner_segment(public_user_id)
    object_id = validate_object_id(object_id)
    variant = validate_variant(variant)
    checksum = validate_sha256_b64(sha256_b64)
    size = validate_byte_count(byte_count)
    target = object_path(owner, object_id, variant)
    pin = object_path(owner, object_id, variant, pin=True)
    with _store_lock():
        try:
            info = os.lstat(target)
        except (FileNotFoundError, NotADirectoryError):
            raise PhotoStoreError("The uploaded object was not found.") from None
        except OSError as exc:
            raise PhotoStoreError("Photo storage is unavailable.", "unavailable") from exc
        if not stat.S_ISREG(info.st_mode):
            raise PhotoStoreError("The uploaded object was not found.")
        mismatch = PhotoStoreError(
            "The uploaded object did not match the declared size and checksum."
        )
        if info.st_size != size:
            raise mismatch
        digest = hashlib.sha256()
        try:
            with open(target, "rb") as fh:
                while True:
                    chunk = fh.read(1024 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
        except OSError as exc:
            raise PhotoStoreError("Photo storage is unavailable.", "unavailable") from exc
        if base64.b64encode(digest.digest()).decode("ascii") != checksum:
            raise mismatch
        version_id = _b64url(digest.digest())
        pinned = _write_pin_path(pin, version_id)
    return {
        "id": object_id,
        "variant": variant,
        "version_id": pinned,
        "byte_count": size,
        "cache_control": "no-store",
    }


def resolve_pinned_object_local(
    public_user_id: str, object_id: str, variant: str, version: str
) -> str:
    owner = validate_owner_segment(public_user_id)
    object_id = validate_object_id(object_id)
    variant = validate_variant(variant)
    if (
        not isinstance(version, str)
        or not version
        or len(version) > _PIN_MAX
        or any(char.isspace() or not char.isprintable() for char in version)
    ):
        raise PhotoStoreError("The photo signature is invalid.", "forbidden")
    pin = read_pin_local(owner, object_id, variant)
    if pin is None or pin != version:
        raise PhotoStoreError("The photo object is not pinned.", "not_found")
    target = object_path(owner, object_id, variant)
    try:
        info = os.lstat(target)
    except (FileNotFoundError, NotADirectoryError):
        raise PhotoStoreError("The photo object is not pinned.", "not_found") from None
    except OSError as exc:
        raise PhotoStoreError("Photo storage is unavailable.", "unavailable") from exc
    if not stat.S_ISREG(info.st_mode):
        raise PhotoStoreError("The photo object is not pinned.", "not_found")
    return target


def delete_photos_local(public_user_id: str, photo_id: str) -> dict[str, Any]:
    owner = validate_owner_segment(public_user_id)
    photo_id = validate_object_id(photo_id)
    root = store_root()
    owner_dir = os.path.join(root, _STORE_PREFIX, owner)
    directory = os.path.join(owner_dir, photo_id)
    if os.path.commonpath([os.path.realpath(owner_dir), root]) != root:
        raise PhotoStoreError("The photo path is not allowed.", "forbidden")
    with _store_lock():
        if not os.path.lexists(directory):
            return {"photo_id": photo_id, "deleted": 0, "cache_control": "no-store"}
        if os.path.islink(directory) or not os.path.isdir(directory):
            raise PhotoStoreError("Photo object deletion did not finish.", "unavailable")
        if os.path.commonpath([os.path.realpath(directory), root]) != root:
            raise PhotoStoreError("The photo path is not allowed.", "forbidden")
        deleted = 0
        try:
            for _dirpath, _dirnames, filenames in os.walk(directory):
                deleted += len(filenames)
            shutil.rmtree(directory)
        except OSError as exc:
            raise PhotoStoreError("Photo object deletion did not finish.", "unavailable") from exc
    return {"photo_id": photo_id, "deleted": deleted, "cache_control": "no-store"}


def plan_upload_post(
    public_user_id: str,
    object_id: str,
    variant: str,
    sha256_b64: str,
    byte_count: int,
    *,
    user_id: int,
) -> dict[str, Any]:
    owner = validate_owner_segment(public_user_id)
    user_id = _validate_user_id(user_id)
    object_id = validate_object_id(object_id)
    variant = validate_variant(variant)
    checksum = validate_sha256_b64(sha256_b64)
    size = validate_byte_count(byte_count)
    token = sign_photo_token(
        {
            "op": "upload",
            "owner": owner,
            "user": user_id,
            "id": object_id,
            "variant": variant,
            "sha256": checksum,
            "size": size,
        }
    )
    return {
        "post": {"url": f"{public_base_url()}{_PHOTO_UPLOAD_PATH}?t={token}", "fields": {}},
        "expires_in": PHOTO_URL_TTL_SECONDS,
    }


def plan_get_url(
    public_user_id: str,
    object_id: str,
    variant: str,
    version: str,
    *,
    user_id: int,
    disposition: Optional[str] = None,
) -> str:
    owner = validate_owner_segment(public_user_id)
    user_id = _validate_user_id(user_id)
    object_id = validate_object_id(object_id)
    variant = validate_variant(variant)
    if (
        not isinstance(version, str)
        or not version
        or len(version) > _PIN_MAX
        or any(char.isspace() or not char.isprintable() for char in version)
    ):
        raise PhotoStoreError("The photo pin is unreadable.", "unavailable")
    payload: dict[str, Any] = {
        "op": "get",
        "owner": owner,
        "user": user_id,
        "id": object_id,
        "variant": variant,
        "version": version,
    }
    if disposition is not None:
        payload["disp"] = disposition
    token = sign_photo_token(payload)
    return f"{public_base_url()}{_PHOTO_OBJECT_PATH}?t={token}"


def content_disposition(name: str) -> str:
    """Attachment header for a stored filename: ASCII fallback plus RFC 5987 UTF-8 name."""
    clean = "".join(c for c in name if unicodedata.category(c) not in ("Cc", "Cf", "Zl", "Zp")) or "photo"
    ascii_name = "".join(
        "_" if not 0x20 <= ord(c) <= 0x7E or c in '"\\;%' else c
        for c in unicodedata.normalize("NFKD", clean)
        if unicodedata.category(c) != "Mn"
    )
    if not ascii_name.strip(" ._"):
        ascii_name = "photo"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{urllib.parse.quote(clean, safe='')}"


def _validate_filenames(filenames, photo_ids: list[str], variant: str) -> None:
    if variant != "original":
        raise PhotoStoreError("Filenames apply to the original only.")
    if not isinstance(filenames, dict) or set(filenames) != set(photo_ids):
        raise PhotoStoreError("Filenames must map exactly the requested photo ids.")
    for name in filenames.values():
        if not isinstance(name, str) or not name or "\x00" in name or len(name.encode("utf-8")) > _FILENAME_MAX_BYTES:
            raise PhotoStoreError("A filename must be 1 to 255 UTF-8 bytes without NUL.")


def validate_object_ids(photo_ids) -> list[str]:
    """A list of at most 100 distinct canonical UUIDs, in caller order."""
    if not isinstance(photo_ids, list) or len(photo_ids) > PHOTO_URL_BATCH_MAX:
        raise PhotoStoreError(f"Photo ids must be a list of at most {PHOTO_URL_BATCH_MAX}.")
    checked = [validate_object_id(photo_id) for photo_id in photo_ids]
    if len(set(checked)) != len(checked):
        raise PhotoStoreError("Photo ids must not repeat.")
    return checked


def _ensure_default_node_ready(user_id: int, deadline: float) -> None:
    try:
        from storage.service import vm_config as vm_service

        config = vm_service.get_config(user_id, vm_service.DEFAULT_NODE)
    except Exception as exc:
        logger.warning("photo default node lookup failed: {}", type(exc).__name__)
        raise PhotoStoreError("Photo storage is unavailable.", "unavailable") from exc
    if config is None or not config.ec2_instance_id or not config.ec2_region:
        return
    if not getattr(config, "enabled", True):
        raise PhotoStoreError("Photo storage is disabled for this node.", "unavailable")
    if not (config.vm_name and config.vm_name.startswith("ssh:")) or not config.api_token:
        return
    from agent.ec2_wake import NodeDisabledError, request_wake_or_probe

    first = True
    while True:
        try:
            if request_wake_or_probe(config, activity=first):
                return
        except NodeDisabledError as exc:
            raise PhotoStoreError("Photo storage is disabled for this node.", "unavailable") from exc
        except Exception as exc:
            logger.warning("photo default node wake probe failed: {}", type(exc).__name__)
        first = False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PhotoStoreError("Photo storage is waking. Retry shortly.", "unavailable")
        time.sleep(min(2.0, remaining))


def _file_service_payload(response) -> dict[str, Any]:
    if 200 <= response.status_code < 300:
        if not response.content:
            return {}
        try:
            data = response.json()
        except ValueError as exc:
            raise PhotoStoreError("Photo storage is unavailable.", "unavailable") from exc
        if not isinstance(data, dict):
            raise PhotoStoreError("Photo storage is unavailable.", "unavailable")
        return data
    code = None
    message = None
    try:
        data = response.json()
    except ValueError:
        data = None
    if isinstance(data, dict) and isinstance(data.get("detail"), dict):
        detail = data["detail"]
        if isinstance(detail.get("code"), str):
            code = detail["code"]
        if isinstance(detail.get("message"), str):
            message = detail["message"]
    if code not in {"invalid", "conflict", "not_found", "unavailable", "forbidden"}:
        code = {409: "conflict", 400: "invalid", 404: "not_found", 403: "forbidden"}.get(
            response.status_code, "unavailable"
        )
    if response.status_code >= 500 and code != "forbidden":
        code = "unavailable"
    if not isinstance(message, str) or not message:
        message = "Photo storage is unavailable."
    raise PhotoStoreError(message, code)


def _has_photo_error_detail(response) -> bool:
    try:
        data = response.json()
    except ValueError:
        return False
    return isinstance(data, dict) and isinstance(data.get("detail"), dict)


def _call_file_service(
    user_id: int, method: str, path: str, payload: Optional[dict[str, Any]] = None
) -> dict[str, Any]:
    import httpx

    signed_payload = None if payload is None else {**payload, "user": user_id}
    body = (
        b""
        if signed_payload is None
        else json.dumps(signed_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )
    url = f"{public_base_url()}{path}?user={user_id}"
    deadline = time.monotonic() + PHOTO_WAKE_TIMEOUT_SECONDS
    while True:
        _ensure_default_node_ready(user_id, deadline)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PhotoStoreError("Photo storage is unavailable.", "unavailable")
        headers = sign_photo_request(method, path, body)
        if payload is not None:
            headers["Content-Type"] = "application/json"
        response = None
        try:
            response = httpx.request(
                method,
                url,
                content=body or None,
                headers=headers,
                timeout=min(60.0, max(5.0, remaining)),
            )
        except httpx.HTTPError as exc:
            logger.warning("photo file-service request failed: {}", type(exc).__name__)
        if response is not None and response.status_code not in _RETRYABLE_STATUSES:
            return _file_service_payload(response)
        if response is not None and _has_photo_error_detail(response):
            return _file_service_payload(response)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PhotoStoreError("Photo storage is unavailable.", "unavailable")
        time.sleep(min(1.0, remaining))


def _fetch_pins(
    user_id: int, public_user_id: str, items: list[tuple[str, str]]
) -> list[Optional[str]]:
    if not items:
        return []
    payload = {
        "owner": public_user_id,
        "items": [{"photo_id": photo_id, "variant": variant} for photo_id, variant in items],
    }
    result = _call_file_service(user_id, "POST", _PHOTO_PINS_PATH, payload)
    pins = result.get("pins")
    if not isinstance(pins, list) or len(pins) != len(items):
        raise PhotoStoreError("Photo storage is unavailable.", "unavailable")
    for value in pins:
        if value is not None and (
            not isinstance(value, str)
            or not value
            or len(value) > _PIN_MAX
            or any(char.isspace() or not char.isprintable() for char in value)
        ):
            raise PhotoStoreError("The photo pin is unreadable.", "unavailable")
    return pins


def authorize_upload(
    user_id: int,
    upload_id: str,
    *,
    sha256_b64: str,
    byte_count: int,
    filename: str,
    file_mtime: str,
    client=None,
) -> dict[str, Any]:
    """Sign a 300s POST for a new original. file_mtime is an untrusted transfer fact."""
    public = _require_owner(user_id)
    upload_id = validate_object_id(upload_id)
    checksum = validate_sha256_b64(sha256_b64)
    size = validate_byte_count(byte_count)
    filename = validate_filename(filename)
    file_mtime = validate_file_mtime(file_mtime)
    pins = _fetch_pins(user_id, public, [(upload_id, "original")])
    if pins[0] is not None:
        raise PhotoStoreError("A ready photo cannot be overwritten.", "conflict")
    grant = plan_upload_post(public, upload_id, "original", checksum, size, user_id=user_id)
    return {
        "upload_id": upload_id,
        "variant": "original",
        "post": grant["post"],
        "expires_in": grant["expires_in"],
        "cache_control": "no-store",
        "filename": filename,
        "file_mtime": file_mtime,
        "byte_count": size,
    }


def authorize_derived_upload(
    user_id: int,
    photo_id: str,
    *,
    variant: str,
    sha256_b64: str,
    byte_count: int,
    client=None,
) -> dict[str, Any]:
    """Sign a 300s POST for thumb or display after the original version is pinned."""
    public = _require_owner(user_id)
    photo_id = validate_object_id(photo_id)
    variant = validate_variant(variant, derived=True)
    checksum = validate_sha256_b64(sha256_b64)
    size = validate_byte_count(byte_count)
    pins = _fetch_pins(user_id, public, [(photo_id, "original"), (photo_id, variant)])
    if pins[0] is None:
        raise PhotoStoreError("The original photo is not pinned.", "not_found")
    if pins[1] is not None:
        raise PhotoStoreError("A ready photo cannot be overwritten.", "conflict")
    grant = plan_upload_post(public, photo_id, variant, checksum, size, user_id=user_id)
    return {
        "photo_id": photo_id,
        "variant": variant,
        "post": grant["post"],
        "expires_in": grant["expires_in"],
        "cache_control": "no-store",
        "byte_count": size,
    }


def verify_and_pin(
    user_id: int,
    object_id: str,
    *,
    variant: str = "original",
    sha256_b64: str,
    byte_count: int,
    client=None,
) -> dict[str, Any]:
    """Verify the stored object's size and checksum on the default node, then pin it."""
    public = _require_owner(user_id)
    object_id = validate_object_id(object_id)
    variant = validate_variant(variant)
    checksum = validate_sha256_b64(sha256_b64)
    size = validate_byte_count(byte_count)
    result = _call_file_service(
        user_id,
        "POST",
        _PHOTO_VERIFY_PIN_PATH,
        {
            "owner": public,
            "photo_id": object_id,
            "variant": variant,
            "sha256": checksum,
            "byte_count": size,
        },
    )
    version_id = result.get("version_id")
    if (
        not isinstance(version_id, str)
        or not version_id
        or len(version_id) > _PIN_MAX
        or any(char.isspace() or not char.isprintable() for char in version_id)
    ):
        raise PhotoStoreError("Photo storage is unavailable.", "unavailable")
    return {
        "id": object_id,
        "variant": variant,
        "version_id": version_id,
        "byte_count": size,
        "cache_control": "no-store",
    }


def authorize_get_batch(
    user_id: int,
    photo_ids: list[str],
    *,
    variant: str,
    filenames: Optional[dict[str, str]] = None,
    client=None,
) -> dict[str, Any]:
    """Sign 300s GETs for the pinned versions of up to 100 ids.

    Order follows the input. Only an absent pin lands in missing; config,
    transport and malformed-pin failures fail the whole call. For the original,
    `filenames` (exactly the ids) makes the browser save the file as an attachment.
    """
    public = _require_owner(user_id)
    photo_ids = validate_object_ids(photo_ids)
    variant = validate_variant(variant)
    if filenames is not None:
        _validate_filenames(filenames, photo_ids, variant)
    data: list[dict[str, Any]] = []
    missing: list[str] = []
    if not photo_ids:
        return {"data": data, "missing": missing}
    pins = _fetch_pins(user_id, public, [(photo_id, variant) for photo_id in photo_ids])
    for photo_id, version_id in zip(photo_ids, pins, strict=True):
        if version_id is None:
            missing.append(photo_id)
            continue
        disposition = content_disposition(filenames[photo_id]) if filenames is not None else None
        url = plan_get_url(public, photo_id, variant, version_id, user_id=user_id, disposition=disposition)
        data.append({
            "photo_id": photo_id,
            "variant": variant,
            "url": url,
            "expires_in": PHOTO_URL_TTL_SECONDS,
            "cache_control": "no-store",
        })
    return {"data": data, "missing": missing}


def authorize_get(
    user_id: int,
    photo_id: str,
    *,
    variant: str,
    client=None,
) -> dict[str, Any]:
    """Sign a GET for the pinned version only."""
    signed = authorize_get_batch(user_id, [photo_id], variant=variant, client=client)
    if not signed["data"]:
        raise PhotoStoreError("The photo object is not pinned.", "not_found")
    return signed["data"][0]


def delete_all_versions(user_id: int, photo_id: str, *, client=None) -> dict[str, Any]:
    """Delete the photo directory. A second call is success."""
    public = _require_owner(user_id)
    photo_id = validate_object_id(photo_id)
    result = _call_file_service(
        user_id,
        "POST",
        _PHOTO_DELETE_PATH,
        {"owner": public, "photo_id": photo_id},
    )
    deleted = result.get("deleted")
    if type(deleted) is not int or deleted < 0:
        deleted = 0
    return {"photo_id": photo_id, "deleted": deleted, "cache_control": "no-store"}
