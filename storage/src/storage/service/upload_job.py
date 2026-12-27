"""Upload authorization, public status and direct placement transport (todo 5103).

Browser bytes no longer stage in S3. ``authorize`` returns a short-lived HMAC
signed multipart URL for the default-node file service (when the target is the
file service host) or for the control plane's temporary upload route (other
nodes are reached over SSH/SFTP). The receiving route streams the bytes into a
temporary part file, verifies the authorized size and SHA-256, places the file
with the flock/atomic rules in ``upload_placement`` and updates the job row.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import tempfile
import time
import uuid
from typing import Any, BinaryIO, Callable, Optional

from loguru import logger

from storage.repository import upload_job as repo
from storage.service import upload_placement, vm_config
from storage.upload_timing import POST_TTL_MS, POST_TTL_SECONDS
from storage.util import get_unix_timestamp

MAX_SIZE_BYTES = 200_000_000
DID_NOT_FINISH = upload_placement.DID_NOT_FINISH
STAGED_EXPIRED = "The staged copy expired. Select the file again."
ATTEMPTS_EXHAUSTED = "The transfer did not complete after 5 attempts."
DESTINATION_CHANGED = "The destination already exists. Select the file again and confirm overwrite."
NOT_A_DIRECTORY = "The upload destination is not a directory. Select another directory."
CHECKSUM_MISMATCH = upload_placement.CHECKSUM_MISMATCH
UPLOAD_NODE_WAKING = "The upload node is waking. Try again shortly."
UPLOAD_UNAVAILABLE = "File uploads are unavailable."

UPLOAD_FILE_SERVICE_PATH = "/api/module/file/upload/content"
UPLOAD_CONTROL_PLANE_PATH = "/api/upload/content"

_UPLOAD_WAKE_TIMEOUT_SECONDS = 110.0
_SPOOL_PREFIX = ".upload-"
_SPOOL_BLOCK = 1024 * 1024
_SPOOL_STALE_SECONDS = upload_placement.PART_STALE_SECONDS
_PLACEMENT_RESULTS = frozenset(
    {"saved", "already_placed", "destination_changed", "not_a_directory", "checksum_mismatch"}
)


class UploadError(Exception):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


def public_base_url() -> str:
    raw = (
        os.environ.get("Y_AGENT_UPLOAD_URL_BASE")
        or os.environ.get("Y_AGENT_WEB_URL")
        or ""
    ).strip()
    if not raw:
        domain = (os.environ.get("DOMAIN_NAME") or "").strip()
        raw = f"https://{domain}" if domain else "https://yovy.app"
    return raw.rstrip("/")


def spool_dir() -> str:
    raw = (os.environ.get("Y_AGENT_UPLOAD_SPOOL_DIR") or "").strip()
    if raw:
        return os.path.realpath(os.path.expanduser(raw))
    return os.path.join(tempfile.gettempdir(), "y-agent-uploads")


def file_service_instance_id(user_id: int) -> str:
    """The EC2 instance hosting this user's default-node file service.

    Every user's default EC2 node runs its own file service; non-default and
    non-EC2 nodes still use the control-plane SSH/SFTP upload route.
    """
    try:
        config = vm_config.get_config(user_id, vm_config.DEFAULT_NODE)
    except Exception:
        return ""
    return (getattr(config, "ec2_instance_id", "") or "").strip() if config else ""


def _signing_key() -> bytes:
    secret = (os.environ.get("JWT_SECRET_KEY") or "").strip()
    if not secret:
        raise UploadError(UPLOAD_UNAVAILABLE, 503)
    return hmac.new(
        secret.encode("utf-8"), b"y-agent-upload-object-v1", hashlib.sha256
    ).digest()


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64url_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def sign_upload_token(
    payload: dict[str, Any],
    *,
    ttl_seconds: int = POST_TTL_SECONDS,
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


def verify_upload_token(
    token: str, *, route: str, now: Optional[int] = None
) -> dict[str, Any]:
    invalid = UploadError("The upload authorization is invalid.", 403)
    if not isinstance(token, str) or token.count(".") != 1:
        raise invalid
    encoded, provided = token.split(".", 1)
    try:
        expected = hmac.new(
            _signing_key(), b"token:" + encoded.encode("ascii"), hashlib.sha256
        ).digest()
        provided_bytes = _b64url_decode(provided)
    except UploadError:
        raise
    except (ValueError, binascii.Error, UnicodeError) as exc:
        raise invalid from exc
    if not hmac.compare_digest(expected, provided_bytes):
        raise invalid
    try:
        payload = json.loads(_b64url_decode(encoded).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
        raise invalid from exc
    if (
        not isinstance(payload, dict)
        or payload.get("op") != "upload"
        or payload.get("route") != route
    ):
        raise invalid
    expires = payload.get("exp")
    if type(expires) is not int:
        raise invalid
    current = int(time.time()) if now is None else int(now)
    if expires <= current:
        raise UploadError("The upload authorization has expired.", 403)
    return payload


def validate_batch_id(value):
    try:
        if str(uuid.UUID(value)) != value:
            raise ValueError()
    except (ValueError, TypeError, AttributeError) as e:
        raise UploadError("The upload batch ID must be a canonical UUID.") from e
    return value


def validate_upload_id(value):
    try:
        if str(uuid.UUID(value)) != value:
            raise ValueError()
    except (ValueError, TypeError, AttributeError) as e:
        raise UploadError("The upload ID must be a canonical UUID.") from e
    return value


def _validate_checksum(checksum):
    try:
        digest = base64.b64decode(checksum, validate=True)
        if len(digest) != 32 or base64.b64encode(digest).decode("ascii") != checksum:
            raise ValueError()
    except (ValueError, binascii.Error, TypeError) as e:
        raise UploadError("The file checksum must be a Base64 SHA-256 digest.") from e
    return checksum


def _validate_size(size_bytes):
    if type(size_bytes) is not int or not 0 <= size_bytes <= MAX_SIZE_BYTES:
        raise UploadError("Each file must be no larger than 200 MB (200,000,000 bytes).")
    return size_bytes


def resolve_owner(public_user_id):
    owner = repo.owner_id(public_user_id)
    if owner is None:
        raise UploadError("The upload owner was not found.", 404)
    return owner


def _ensure_target_ready(user_id: int, canonical: str, config, deadline: float) -> None:
    if config is None or not config.ec2_instance_id or not config.ec2_region:
        return
    if canonical != vm_config.DEFAULT_NODE:
        return
    if not getattr(config, "enabled", True):
        raise UploadError("The upload target node is disabled.", 503)
    if not (config.vm_name and config.vm_name.startswith("ssh:")) or not config.api_token:
        return
    from agent.ec2_wake import NodeDisabledError, request_wake_or_probe

    first = True
    while True:
        try:
            if request_wake_or_probe(config, activity=first):
                return
        except NodeDisabledError as exc:
            raise UploadError("The upload target node is disabled.", 503) from exc
        except Exception as exc:
            logger.warning("upload target node wake probe failed: {}", type(exc).__name__)
        first = False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise UploadError(UPLOAD_NODE_WAKING, 503)
        time.sleep(min(2.0, remaining))


def authorize(public_user_id, *, batch_id, filename, size_bytes, checksum_sha256_b64,
              dest_dir, vm_name="default", work_dir=None, overwrite_ack=False):
    validate_batch_id(batch_id)
    if (not filename or filename in {".", ".."} or any(c in filename for c in "/\\\0")
            or len(filename.encode("utf-8")) > 255):
        raise UploadError("Choose a filename without separators and no longer than 255 bytes.")
    _validate_size(size_bytes)
    _validate_checksum(checksum_sha256_b64)
    if not dest_dir or "\0" in dest_dir or (work_dir is not None and "\0" in work_dir):
        raise UploadError("Choose a valid upload destination directory.")
    owner = resolve_owner(public_user_id)
    canonical = vm_config.normalize_node_name(vm_name)
    vm = vm_config.get_config(owner, canonical)
    if vm is None:
        raise UploadError("No upload VM is configured for your account.", 404)
    fs_instance = file_service_instance_id(owner)
    route = "file" if (
        canonical == vm_config.DEFAULT_NODE
        and fs_instance
        and getattr(vm, "ec2_instance_id", None) == fs_instance
    ) else "control"
    deadline = time.monotonic() + _UPLOAD_WAKE_TIMEOUT_SECONDS
    _ensure_target_ready(owner, canonical, vm, deadline)
    upload_id = str(uuid.uuid4())
    key = f"uploads/{public_user_id}/{upload_id}"
    effective_work_dir = work_dir if work_dir is not None else (vm.work_dir or "")
    token_payload = {
        "op": "upload",
        "route": route,
        "user": owner,
        "upload_id": upload_id,
        "sha256": checksum_sha256_b64,
        "size": size_bytes,
        "filename": filename,
        "dest_dir": dest_dir,
        "work_dir": effective_work_dir,
    }
    if route == "file":
        token_payload["instance"] = vm.ec2_instance_id
    token = sign_upload_token(token_payload)
    row = repo.create(owner, upload_id=upload_id, batch_id=batch_id, vm_name=canonical,
                      work_dir=effective_work_dir,
                      dest_dir=dest_dir, filename=filename, size_bytes=size_bytes,
                      expected_checksum_sha256_b64=checksum_sha256_b64, staging_key=key,
                      overwrite_ack=overwrite_ack)
    path = UPLOAD_FILE_SERVICE_PATH if route == "file" else UPLOAD_CONTROL_PLANE_PATH
    post = {"url": f"{public_base_url()}{path}?t={token}", "fields": {}}
    return {"job": public_job(row), "post": post,
            "expires_at_unix": row["created_at_unix"] + POST_TTL_MS,
            "max_size_bytes": MAX_SIZE_BYTES}


def public_job(row):
    status, error = row["status"], row["error"]
    return {
        **{key: row[key] for key in ("upload_id", "batch_id", "vm_name", "work_dir", "dest_dir", "filename",
                                    "size_bytes", "created_at_unix", "updated_at_unix", "saved_at")},
        "state": {"authorized": "uploading", "staged": "waiting"}.get(status, status),
        "error": error,
        # Direct placement keeps no staged copy, so a failed file must be selected again.
        "retryable": False,
    }


def get_batch(public_user_id, batch_id):
    validate_batch_id(batch_id)
    rows = repo.batch(resolve_owner(public_user_id), batch_id)
    if not rows:
        raise UploadError("The upload batch was not found.", 404)
    return {"batch_id": batch_id, "jobs": [public_job(row) for row in rows]}


def get_active(public_user_id):
    batches = {}
    for row in repo.active(resolve_owner(public_user_id)):
        batches.setdefault(row["batch_id"], []).append(public_job(row))
    return {"batches": [{"batch_id": key, "jobs": jobs} for key, jobs in batches.items()]}


def retry_upload(public_user_id, upload_id):
    owner = resolve_owner(public_user_id)
    row = repo.get(owner, upload_id)
    if not row:
        raise UploadError("The upload was not found.", 404)
    if row["status"] != "failed":
        raise UploadError("Only a failed upload can be retried.", 409)
    raise UploadError(row["error"] or STAGED_EXPIRED, 409)


def _token_placement(payload: dict[str, Any]) -> dict[str, Any]:
    """Validated placement fields carried by the signed upload token."""
    filename = payload.get("filename")
    dest_dir = payload.get("dest_dir")
    work_dir = payload.get("work_dir")
    if (
        not isinstance(filename, str)
        or not filename
        or filename in {".", ".."}
        or any(c in filename for c in "/\\\0")
        or len(filename.encode("utf-8")) > 255
        or not isinstance(dest_dir, str)
        or not dest_dir
        or "\0" in dest_dir
        or not isinstance(work_dir, str)
        or "\0" in work_dir
    ):
        raise UploadError("The upload authorization is invalid.", 403)
    return {"filename": filename, "dest_dir": dest_dir, "work_dir": work_dir}


def begin_upload(payload: dict[str, Any]):
    """Claim one authorized upload for direct placement.

    Returns ``(row, lease_token)``; an already saved row returns ``(row, None)``
    so a repeated POST is idempotent. A row already claimed by an in-flight
    placement re-attaches with its existing lease instead of failing with 409,
    so a repeated POST or a legacy node handler that also calls ``begin_upload``
    never creates a second claim. Any other state raises ``UploadError``.
    Reads only plaintext state columns and takes the classified placement fields
    from the signed token, so a tenant node needs no master key.
    """
    if not isinstance(payload, dict):
        raise UploadError("The upload authorization is invalid.", 403)
    user = payload.get("user")
    if type(user) is not int:
        raise UploadError("The upload authorization is invalid.", 403)
    upload_id = validate_upload_id(payload.get("upload_id"))
    checksum = _validate_checksum(payload.get("sha256"))
    size = _validate_size(payload.get("size"))
    placement = _token_placement(payload)
    row = repo.get_plain(user, upload_id)
    if row is None:
        raise UploadError("The upload was not found.", 404)
    if row["size_bytes"] != size or row["expected_checksum_sha256_b64"] != checksum:
        raise UploadError("The upload authorization is invalid.", 403)
    if row["status"] == "saved":
        return {**row, **placement}, None
    if row["status"] == "transferring":
        existing_lease = row.get("lease_token")
        if isinstance(existing_lease, str) and existing_lease:
            return {**row, **placement}, existing_lease
        raise UploadError("The upload state changed. Refresh its status.", 409)
    if row["status"] != "authorized":
        raise UploadError("The upload state changed. Refresh its status.", 409)
    lease_token = str(uuid.uuid4())
    claimed = repo.start_authorized(user, upload_id, lease_token, get_unix_timestamp())
    if claimed is None:
        current = repo.get_plain(user, upload_id)
        if current is not None and current["status"] == "saved":
            return {**current, **placement}, None
        raise UploadError("The upload state changed. Refresh its status.", 409)
    return {**claimed, **placement}, lease_token


def finish_placement(user_id: int, upload_id: str, lease_token: str, result: str):
    if result in {"saved", "already_placed"}:
        status, error = "saved", None
    else:
        status = "failed"
        error = {
            "destination_changed": DESTINATION_CHANGED,
            "not_a_directory": NOT_A_DIRECTORY,
            "checksum_mismatch": CHECKSUM_MISMATCH,
            "error": DID_NOT_FINISH,
        }.get(result, DID_NOT_FINISH)
    row = repo.finish_attempt(user_id, upload_id, lease_token, status, error)
    if row is not None:
        return row
    current = repo.get_plain(user_id, upload_id)
    if current is None:
        raise UploadError("The upload was not found.", 404)
    # A terminal row already holds the authoritative outcome (for example a
    # legacy node that finished placement itself, or an upstream failure with
    # its own error). Never overwrite it with a later DID_NOT_FINISH.
    if current["status"] in {"saved", "failed"}:
        return current
    raise UploadError("The upload state changed. Refresh its status.", 409)


def accept_local_stream(row, lease_token: str, stream: BinaryIO):
    result = upload_placement.place_local_stream(
        stream,
        upload_id=row["upload_id"],
        lease_token=lease_token,
        dest_dir=row["dest_dir"],
        filename=row["filename"],
        size_bytes=row["size_bytes"],
        expected_checksum_sha256_b64=row["expected_checksum_sha256_b64"],
        overwrite_ack=bool(row["overwrite_ack"]),
        work_dir=row["work_dir"] or "",
    )
    return finish_placement(row["user_id"], row["upload_id"], lease_token, result), result


def _unlink_quiet(path: Optional[str]) -> None:
    if not path:
        return
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError:
        pass


def spool_upload_stream(
    stream: BinaryIO,
    *,
    upload_id: str,
    size_bytes: int,
    expected_checksum_sha256_b64: str,
) -> tuple[Optional[str], str]:
    """Copy a control-plane upload into the spool directory, verifying it.

    Returns ``(path, "ready")`` or ``(None, "checksum_mismatch"|"error")``.
    The caller owns removing a ready path.
    """
    directory = spool_dir()
    temporary = None
    try:
        os.makedirs(directory, mode=0o700, exist_ok=True)
        fd, temporary = tempfile.mkstemp(
            prefix=f"{_SPOOL_PREFIX}{upload_id}-", dir=directory
        )
    except OSError:
        return None, "error"
    try:
        digest = hashlib.sha256()
        total = 0
        with os.fdopen(fd, "wb") as output:
            while True:
                block = stream.read(_SPOOL_BLOCK)
                if not block:
                    break
                total += len(block)
                if total > size_bytes:
                    raise upload_placement.ChecksumMismatch()
                digest.update(block)
                output.write(block)
            output.flush()
            os.fsync(output.fileno())
        if (
            total != size_bytes
            or base64.b64encode(digest.digest()).decode("ascii")
            != expected_checksum_sha256_b64
        ):
            raise upload_placement.ChecksumMismatch()
        os.chmod(temporary, 0o600)
        return temporary, "ready"
    except upload_placement.ChecksumMismatch:
        _unlink_quiet(temporary)
        return None, "checksum_mismatch"
    except OSError:
        _unlink_quiet(temporary)
        return None, "error"


def accept_remote_stream(
    row,
    lease_token: str,
    stream: BinaryIO,
    place_file: Callable[[dict[str, Any], str, str], str],
):
    temporary, spool_result = spool_upload_stream(
        stream,
        upload_id=row["upload_id"],
        size_bytes=row["size_bytes"],
        expected_checksum_sha256_b64=row["expected_checksum_sha256_b64"],
    )
    if spool_result != "ready":
        result = spool_result
    else:
        try:
            result = place_file(row, lease_token, temporary)
            if result not in _PLACEMENT_RESULTS:
                result = "error"
        except Exception:
            logger.exception("[upload] remote placement failed upload={}", row["upload_id"])
            result = "error"
        finally:
            _unlink_quiet(temporary)
    return finish_placement(row["user_id"], row["upload_id"], lease_token, result), result


def cleanup_stale_temp_files(
    now_ms: Optional[int] = None, max_age_seconds: int = _SPOOL_STALE_SECONDS
) -> int:
    """Remove abandoned control-plane spool files older than ``max_age_seconds``."""
    directory = spool_dir()
    cutoff = (time.time() if now_ms is None else now_ms / 1000.0) - max_age_seconds
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return 0
    removed = 0
    for entry in entries:
        if not entry.name.startswith(_SPOOL_PREFIX):
            continue
        try:
            if (
                entry.is_file(follow_symlinks=False)
                and entry.stat(follow_symlinks=False).st_mtime <= cutoff
            ):
                os.unlink(entry.path)
                removed += 1
        except OSError:
            continue
    return removed


# The worker uses the same service boundary; state transitions remain single SQL statements.
get = repo.get
get_many = repo.get_many
promote = repo.promote
claim = repo.claim
finish_attempt = repo.finish_attempt
recovery_candidates = repo.recovery_candidates
recover = repo.recover
