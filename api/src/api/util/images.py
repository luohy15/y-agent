import base64
import binascii
import errno
import io
import os
import re
import shlex
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol
from urllib.parse import urlparse
from uuid import uuid4

from fastapi import HTTPException
from loguru import logger

IMAGE_ASSETS_DIR = Path(os.environ.get("Y_AGENT_IMAGE_DIR", "/Users/roy/luohy15/assets/images"))
_ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
_ALLOWED_IMAGE_FORMATS = {"JPEG": ".jpg", "MPO": ".jpg", "PNG": ".png", "GIF": ".gif", "WEBP": ".webp"}
_MAX_IMAGE_UPLOAD_BYTES = 10 * 1024 * 1024
# Reject images whose decoded dimensions could expand into hundreds of MB
# (todo 5232), before any full pixel decode.
MAX_IMAGE_PIXELS = 25_000_000
MAX_IMAGE_EDGE = 10_000
CHAT_IMAGES_SUBDIR = "chat"
MAX_CHAT_IMAGE_BYTES = _MAX_IMAGE_UPLOAD_BYTES


def chat_images_root() -> Path:
    return IMAGE_ASSETS_DIR.expanduser().resolve() / CHAT_IMAGES_SUBDIR


def chat_image_dest(batch_id: str) -> str:
    """Node-side directory holding one composer image batch (todo 5086)."""
    from storage.service.upload_job import validate_batch_id

    validate_batch_id(batch_id)
    return str(chat_images_root() / batch_id)


def validate_chat_image_upload(filename: str, size_bytes: int) -> None:
    """Reject composer images outside the supported suffix/size contract."""
    suffix = Path(Path(filename or "").name).suffix.lower()
    if suffix not in _ALLOWED_IMAGE_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail="image uploads support .jpg, .jpeg, .png, .gif and .webp files",
        )
    if size_bytes > MAX_CHAT_IMAGE_BYTES:
        raise HTTPException(status_code=400, detail="image upload exceeds 10 MB")


def chat_image_path_from_upload(dest_dir: str, filename: str) -> str:
    """Resolve a saved upload row to a composer image path.

    The path must stay under the chat images root with a bare filename and a
    supported image suffix, so another upload row cannot masquerade as an image.
    """
    if not filename or Path(filename).name != filename:
        raise HTTPException(status_code=400, detail="invalid image upload filename")
    if Path(filename).suffix.lower() not in _ALLOWED_IMAGE_EXTENSIONS:
        raise HTTPException(status_code=400, detail="unsupported image extension")
    root = chat_images_root()
    directory = Path(dest_dir).expanduser().resolve()
    if directory == root or root not in directory.parents:
        raise HTTPException(status_code=400, detail="image upload path is outside the chat image directory")
    path = (directory / filename).resolve()
    if root not in path.parents or path.suffix.lower() not in _ALLOWED_IMAGE_EXTENSIONS:
        raise HTTPException(status_code=400, detail="image upload path is outside the chat image directory")
    return str(path)
_REMOTE_IMAGE_SCHEMES = {"http", "https"}


class ImageRejected(ValueError):
    """An inbound image that cannot be stored.

    `code` is `too_large` or `unsupported_type`.
    """

    def __init__(self, code):
        super().__init__(code)
        self.code = code


# Keep Pillow/HEIF off the API import path (todo 5080); register the opener once.
_PIL_READY = False


def _load_pil():
    global _PIL_READY
    from PIL import Image

    if not _PIL_READY:
        import pillow_heif

        pillow_heif.register_heif_opener()
        _PIL_READY = True
    return Image


def is_remote_image_reference(image_path: str) -> bool:
    return urlparse(image_path).scheme.lower() in _REMOTE_IMAGE_SCHEMES


class ImageUploadLike(Protocol):
    filename: str
    content_base64: str


def resolve_send_image_path(image_path: str, *, require_exists: bool = True) -> Path | str:
    if not image_path or not image_path.strip():
        raise HTTPException(status_code=400, detail="image path cannot be empty")
    if is_remote_image_reference(image_path):
        return image_path
    path = Path(image_path).expanduser().resolve()
    assets_dir = IMAGE_ASSETS_DIR.expanduser().resolve()
    if path.suffix.lower() not in _ALLOWED_IMAGE_EXTENSIONS:
        raise HTTPException(status_code=400, detail="unsupported image extension")
    if path != assets_dir and assets_dir not in path.parents:
        raise HTTPException(status_code=400, detail="image path must be under assets image dir")
    if require_exists and (not path.exists() or not path.is_file()):
        raise HTTPException(status_code=400, detail="image path does not exist")
    return path


def decode_send_image_upload(upload: ImageUploadLike, *, prefix: str) -> tuple[str, bytes]:
    """Validate and decode a send-image upload to a sanitised filename and bytes.

    `prefix` is accepted for call-site symmetry with `save_send_image_upload`;
    the returned filename is the sanitised original basename (stem + suffix).
    """
    filename = Path(upload.filename or "").name
    if not filename:
        raise HTTPException(status_code=400, detail="image filename is required")
    suffix = Path(filename).suffix.lower()
    if suffix not in _ALLOWED_IMAGE_EXTENSIONS:
        raise HTTPException(status_code=400, detail="unsupported image extension")
    try:
        data = base64.b64decode(upload.content_base64, validate=True)
    except (binascii.Error, ValueError) as e:
        raise HTTPException(status_code=400, detail="invalid image_uploads content_base64") from e
    if len(data) > _MAX_IMAGE_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="image upload exceeds 10 MB")

    safe_stem = re.sub(r"[^a-zA-Z0-9_-]", "-", Path(filename).stem).strip("-") or "image"
    return f"{safe_stem}{suffix}", data


def save_send_image_upload(upload: ImageUploadLike, *, prefix: str = "upload", vm_config=None) -> str:
    filename, data = decode_send_image_upload(upload, prefix=prefix)
    suffix = Path(filename).suffix.lower()
    return save_image_bytes(data, prefix=f"{prefix}-{Path(filename).stem}", suffix=suffix, vm_config=vm_config)


def _image_name(prefix: str, suffix: str) -> str:
    safe_prefix = re.sub(r"[^a-zA-Z0-9_-]", "-", prefix).strip("-") or "image"
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%f")[:-3] + "Z"
    return f"{safe_prefix}-{timestamp}-{uuid4().hex[:8]}{suffix}"


def ssh_put_image_bytes(content: bytes, *, prefix: str, suffix: str, vm_config) -> str:
    suffix = suffix.lower()
    if not suffix.startswith("."):
        suffix = f".{suffix}"
    if suffix not in _ALLOWED_IMAGE_EXTENSIONS:
        raise HTTPException(status_code=400, detail="unsupported image extension")
    if vm_config is None or not getattr(vm_config, "vm_name", None) or not getattr(vm_config, "api_token", None):
        raise HTTPException(status_code=503, detail="vm_config with SSH credentials is required to store image bytes")

    image_name = _image_name(prefix, suffix)
    assets_dir = IMAGE_ASSETS_DIR.expanduser().resolve()
    image_path = assets_dir / image_name
    pool = None
    sftp = None
    try:
        # Keep the agent layer (paramiko/cryptography/boto3) out of the API
        # import path until an image actually needs SSH upload.
        from agent.ec2_wake import ensure_and_touch_vm
        from agent.ssh_pool import SSHPool

        ensure_and_touch_vm(vm_config)
        pool = SSHPool()
        client = pool.get_or_create(vm_config)
        client.exec_command(f"mkdir -p {shlex.quote(str(assets_dir))}")
        sftp = client.open_sftp()
        with sftp.open(str(image_path), "wb") as remote_file:
            remote_file.write(content)
        return str(image_path)
    except Exception as exc:
        logger.exception("ssh image upload failed: {}", exc)
        raise HTTPException(status_code=503, detail="failed to store image on EC2; retry after VM is reachable") from exc
    finally:
        if sftp is not None:
            try:
                sftp.close()
            except Exception:
                pass
        if pool is not None:
            pool.close_all()


def save_image_bytes(content: bytes, *, prefix: str, suffix: str, vm_config=None) -> str:
    suffix = suffix.lower()
    if not suffix.startswith("."):
        suffix = f".{suffix}"
    if suffix not in _ALLOWED_IMAGE_EXTENSIONS:
        raise HTTPException(status_code=400, detail="unsupported image extension")

    image_name = _image_name(prefix, suffix)
    assets_dir = IMAGE_ASSETS_DIR.expanduser().resolve()
    mirror_path = None
    try:
        assets_dir.mkdir(parents=True, exist_ok=True)
        image_path = assets_dir / image_name
        image_path.write_bytes(content)
        mirror_path = str(image_path)
    except OSError as exc:
        if exc.errno not in (errno.EROFS, errno.EACCES, errno.EPERM):
            raise

    if mirror_path is None:
        mirror_path = ssh_put_image_bytes(content, prefix=prefix, suffix=suffix, vm_config=vm_config)
    return mirror_path


def normalize_image_bytes(content: bytes, *, max_bytes: int = _MAX_IMAGE_UPLOAD_BYTES) -> tuple[bytes, str]:
    """Validate an inbound image and return `(bytes, suffix)`.

    JPEG / PNG / GIF / WEBP pass through unchanged, as does the MPO
    multi-picture container some phone JPEGs report (stored with a `.jpg`
    suffix). HEIF / HEIC, the iOS original encoding, is re-encoded to an RGB
    JPEG. Any other format, an unreadable file, or a result over the cap is
    rejected with `ImageRejected`.
    """
    if not content:
        raise ImageRejected("unsupported_type")
    if len(content) > max_bytes:
        raise ImageRejected("too_large")
    Image = _load_pil()
    try:
        with Image.open(io.BytesIO(content)) as image:
            width, height = image.size
            if (
                width <= 0
                or height <= 0
                or width > MAX_IMAGE_EDGE
                or height > MAX_IMAGE_EDGE
                or width * height > MAX_IMAGE_PIXELS
            ):
                raise ImageRejected("too_large")
            image_format = (image.format or "").upper()
            if image_format in _ALLOWED_IMAGE_FORMATS:
                image.verify()
                return content, _ALLOWED_IMAGE_FORMATS[image_format]
            if image_format not in ("HEIF", "HEIC"):
                raise ImageRejected("unsupported_type")
            image.load()
            converted = image.convert("RGB")
    except ImageRejected:
        raise
    except Image.DecompressionBombError:
        raise ImageRejected("too_large") from None
    except Exception:
        raise ImageRejected("unsupported_type") from None
    buffer = io.BytesIO()
    converted.save(buffer, format="JPEG", quality=95)
    data = buffer.getvalue()
    if len(data) > max_bytes:
        raise ImageRejected("too_large")
    return data, ".jpg"


def resolve_message_image_paths(images: list[str] | None, image_uploads: list[ImageUploadLike] | None, *, prefix: str = "upload", vm_config=None) -> list[str] | None:
    safe_paths = [str(resolve_send_image_path(image_path, require_exists=False)) for image_path in (images or [])]
    safe_paths.extend(str(save_send_image_upload(upload, prefix=prefix, vm_config=vm_config)) for upload in (image_uploads or []))
    return safe_paths or None
