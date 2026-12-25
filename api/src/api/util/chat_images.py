"""Private-S3 helpers for local chat image attachments (todo 5057).

Object keys mirror workspace paths relative to ``Y_AGENT_HOME``. Short-lived
owner-authenticated GET URLs are CloudFront signed URLs for the private bucket
when configured, otherwise S3 presigned URLs; neither makes the bucket public.
Callers fall back to the existing raw file proxy when a key cannot be signed.
"""

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import threading
import time
from typing import Any, Optional
from urllib.parse import quote

from loguru import logger

WORKSPACE_HOME = Path(os.environ.get("Y_AGENT_HOME") or "/Users/roy/luohy15").expanduser()
ALLOWED_IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".gif", ".webp"})
IMAGE_CONTENT_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
}
PRESIGN_EXPIRES_IN = 3600
PRESIGN_CACHE_CONTROL = "private, max-age=3600"
URL_CACHE_MAX_SIZE = 2048
URL_CACHE_REUSE_MAX_AGE_SECONDS = 1800
URL_CACHE_REUSE_MIN_REMAINING_SECONDS = 300
MAX_REFILL_IMAGE_BYTES = 25 * 1024 * 1024
MAX_IMAGE_URL_PATHS = 50
SFTP_TIMEOUT_SECONDS = 8
CDN_DOMAIN_ENV = "Y_AGENT_CHAT_IMAGE_CDN_DOMAIN"
CDN_KEY_PAIR_ID_ENV = "Y_AGENT_CHAT_IMAGE_CDN_KEY_PAIR_ID"
CDN_PRIVATE_KEY_PARAMETER_ENV = "Y_AGENT_CHAT_IMAGE_CDN_PRIVATE_KEY_PARAMETER"

_S3_CLIENT = None
_S3_CLIENT_LOCK = threading.Lock()
_SSM_CLIENT = None
_SSM_CLIENT_LOCK = threading.Lock()
_INFLIGHT = {}
_INFLIGHT_LOCK = threading.Lock()
_URL_CACHE: "OrderedDict[tuple[str, str], dict[str, Any]]" = OrderedDict()
_URL_CACHE_LOCK = threading.Lock()
_CDN_PRIVATE_KEY_CACHE: dict[str, Any] = {}
_CDN_PRIVATE_KEY_LOCK = threading.Lock()
_SSH_POOL = None
_SSH_POOL_LOCK = threading.Lock()


def workspace_image_key(path: str) -> Optional[str]:
    """Return the workspace-relative S3 key for a supported chat image path.

    Accepts a workspace-home absolute path or a workspace-relative ``assets/``
    path with a supported image extension, rejecting traversal and other
    shapes. The original case is preserved.
    """
    if not isinstance(path, str) or not path or "\0" in path or "\\" in path:
        return None
    if path.startswith("/"):
        home = str(WORKSPACE_HOME)
        if not path.startswith(f"{home}/"):
            return None
        relative = path[len(home) + 1:]
    else:
        if not path.startswith("assets/"):
            return None
        relative = path
    segments = relative.split("/")
    if any(segment in {"", ".", ".."} for segment in segments):
        return None
    if Path(relative).suffix.lower() not in ALLOWED_IMAGE_EXTENSIONS:
        return None
    return relative


def _bucket() -> str:
    return os.environ.get("Y_AGENT_S3_BUCKET", "").strip()


def _content_type(key: str) -> str:
    return IMAGE_CONTENT_TYPES.get(Path(key).suffix.lower(), "application/octet-stream")


def _s3_client():
    global _S3_CLIENT
    if _S3_CLIENT is None:
        with _S3_CLIENT_LOCK:
            if _S3_CLIENT is None:
                import boto3
                from botocore.config import Config

                _S3_CLIENT = boto3.client("s3", config=Config(signature_version="s3v4"))
    return _S3_CLIENT


def _get_ssh_pool():
    global _SSH_POOL
    if _SSH_POOL is None:
        with _SSH_POOL_LOCK:
            if _SSH_POOL is None:
                from agent.ssh_pool import SSHPool

                _SSH_POOL = SSHPool()
    return _SSH_POOL


def _s3_error_code(exc) -> str:
    from botocore.exceptions import ClientError

    if isinstance(exc, ClientError):
        return str(exc.response.get("Error", {}).get("Code", ""))
    return ""


def _ssm_client():
    global _SSM_CLIENT
    if _SSM_CLIENT is None:
        with _SSM_CLIENT_LOCK:
            if _SSM_CLIENT is None:
                import boto3

                _SSM_CLIENT = boto3.client("ssm")
    return _SSM_CLIENT


def _cdn_domain() -> str:
    raw = os.environ.get(CDN_DOMAIN_ENV, "").strip()
    if raw.startswith("https://"):
        raw = raw[len("https://"):]
    return raw.rstrip("/")


def _cdn_private_key(parameter: str):
    with _CDN_PRIVATE_KEY_LOCK:
        cached = _CDN_PRIVATE_KEY_CACHE.get(parameter)
        if cached is not None:
            return cached
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    response = _ssm_client().get_parameter(Name=parameter, WithDecryption=True)
    key = serialization.load_pem_private_key(
        response["Parameter"]["Value"].encode("ascii"),
        password=None,
    )
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ValueError("chat image CloudFront private key is not RSA")
    with _CDN_PRIVATE_KEY_LOCK:
        _CDN_PRIVATE_KEY_CACHE[parameter] = key
    return key


def _cloudfront_signed_url(key: str) -> Optional[str]:
    domain = _cdn_domain()
    key_pair_id = os.environ.get(CDN_KEY_PAIR_ID_ENV, "").strip()
    parameter = os.environ.get(CDN_PRIVATE_KEY_PARAMETER_ENV, "").strip()
    if not domain or not key_pair_id or not parameter:
        logger.warning("chat image CloudFront sign skipped (unconfigured) key={}", key)
        return None
    try:
        from botocore.signers import CloudFrontSigner
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding

        private_key = _cdn_private_key(parameter)

        def rsa_signer(message: bytes) -> bytes:
            return private_key.sign(message, padding.PKCS1v15(), hashes.SHA1())

        resource = f"https://{domain}/{quote(key, safe='/')}"
        signer = CloudFrontSigner(key_pair_id, rsa_signer)
        return signer.generate_presigned_url(
            resource,
            date_less_than=datetime.now(timezone.utc) + timedelta(seconds=PRESIGN_EXPIRES_IN),
        )
    except Exception as exc:
        logger.warning("chat image CloudFront sign failed key={}: {}", key, exc)
        return None


def _url_cache_get(bucket: str, key: str) -> Optional[dict[str, Any]]:
    now = time.monotonic()
    cache_key = (bucket, key)
    with _URL_CACHE_LOCK:
        cached = _URL_CACHE.get(cache_key)
        if cached is None:
            return None
        remaining = int(cached["expires_at"] - now)
        if (
            now - cached["cached_at"] > URL_CACHE_REUSE_MAX_AGE_SECONDS
            or remaining <= URL_CACHE_REUSE_MIN_REMAINING_SECONDS
        ):
            del _URL_CACHE[cache_key]
            return None
        _URL_CACHE.move_to_end(cache_key)
        return {"url": cached["url"], "expires_in": remaining}


def _url_cache_put(bucket: str, key: str, url: str) -> None:
    now = time.monotonic()
    cache_key = (bucket, key)
    with _URL_CACHE_LOCK:
        _URL_CACHE[cache_key] = {
            "url": url,
            "expires_at": now + PRESIGN_EXPIRES_IN,
            "cached_at": now,
        }
        _URL_CACHE.move_to_end(cache_key)
        while len(_URL_CACHE) > URL_CACHE_MAX_SIZE:
            _URL_CACHE.popitem(last=False)


def _url_cache_invalidate(bucket: str, key: str) -> None:
    with _URL_CACHE_LOCK:
        _URL_CACHE.pop((bucket, key), None)


def upload_workspace_image(image_path: str, content: bytes) -> None:
    """Best-effort mirror of an uploaded workspace image to its S3 key."""
    key = workspace_image_key(str(image_path))
    bucket = _bucket()
    if not key or not bucket:
        return
    try:
        _s3_client().put_object(
            Bucket=bucket,
            Key=key,
            Body=content,
            ContentType=_content_type(key),
        )
        _url_cache_invalidate(bucket, key)
    except Exception as exc:
        logger.warning("chat image S3 upload failed key={}: {}", key, exc)


def _read_local_bytes(path: Path, key: str) -> Optional[bytes]:
    try:
        if not path.is_file() or path.stat().st_size > MAX_REFILL_IMAGE_BYTES:
            return None
        data = path.read_bytes()
    except OSError as exc:
        logger.info("chat image local read failed key={}: {}", key, exc)
        return None
    if len(data) > MAX_REFILL_IMAGE_BYTES:
        return None
    return data


def _read_node_sftp_bytes(vm_config, path: Path, key: str) -> Optional[bytes]:
    try:
        from agent.ec2_wake import is_vm_asleep

        if is_vm_asleep(vm_config):
            logger.info("chat image S3 refill skipped, default node asleep key={}", key)
            return None
    except Exception as exc:
        logger.warning("chat image node state check failed key={}: {}", key, exc)

    pool = _get_ssh_pool()
    try:
        client = pool.borrow_vm(vm_config, timeout=SFTP_TIMEOUT_SECONDS)
    except Exception as exc:
        logger.warning("chat image SFTP connect failed key={}: {}", key, exc)
        return None

    sftp = None
    try:
        sftp = client.open_sftp()
        if sftp.stat(str(path)).st_size > MAX_REFILL_IMAGE_BYTES:
            return None
        with sftp.open(str(path), "rb") as remote_file:
            data = remote_file.read(MAX_REFILL_IMAGE_BYTES + 1)
        if len(data) > MAX_REFILL_IMAGE_BYTES:
            return None
        return data
    except Exception as exc:
        logger.info("chat image SFTP read failed key={}: {}", key, exc)
        return None
    finally:
        if sftp is not None:
            try:
                sftp.close()
            except Exception:
                pass
        pool.return_vm(vm_config, client)


def _read_workspace_bytes(user_id: int, key: str) -> Optional[bytes]:
    from agent.config import resolve_vm_config

    path = WORKSPACE_HOME / key
    try:
        vm_config = resolve_vm_config(user_id)
    except Exception as exc:
        logger.warning("chat image default node resolve failed key={}: {}", key, exc)
        return None
    if not getattr(vm_config, "api_token", None):
        return _read_local_bytes(path, key)
    return _read_node_sftp_bytes(vm_config, path, key)


def _refill_object(user_id: int, key: str, bucket: str, s3) -> bool:
    data = _read_workspace_bytes(user_id, key)
    if data is None:
        return False
    try:
        s3.put_object(Bucket=bucket, Key=key, Body=data, ContentType=_content_type(key))
        _url_cache_invalidate(bucket, key)
        return True
    except Exception as exc:
        logger.warning("chat image S3 refill failed key={}: {}", key, exc)
        return False


def _resolve_key(user_id: int, key: str) -> Optional[dict[str, Any]]:
    bucket = _bucket()
    if not bucket:
        return None
    cached = _url_cache_get(bucket, key)
    if cached is not None:
        return cached
    try:
        s3 = _s3_client()
        try:
            s3.head_object(Bucket=bucket, Key=key)
        except Exception as exc:
            code = _s3_error_code(exc)
            if code not in {"404", "NoSuchKey", "NotFound"}:
                logger.warning("chat image head failed key={} code={}", key, code or type(exc).__name__)
                return None
            if not _refill_object(user_id, key, bucket, s3):
                return None
        url = _cloudfront_signed_url(key)
        if url is None:
            url = s3.generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": bucket,
                    "Key": key,
                    "ResponseCacheControl": PRESIGN_CACHE_CONTROL,
                },
                ExpiresIn=PRESIGN_EXPIRES_IN,
            )
        _url_cache_put(bucket, key, url)
        return {"url": url, "expires_in": PRESIGN_EXPIRES_IN}
    except Exception as exc:
        logger.warning("chat image presign failed key={}: {}", key, exc)
        return None


def _resolve_singleflight(user_id: int, key: str) -> Optional[dict[str, Any]]:
    with _INFLIGHT_LOCK:
        flight = _INFLIGHT.get(key)
        if flight is None:
            flight = {"event": threading.Event(), "result": None}
            _INFLIGHT[key] = flight
            leader = True
        else:
            leader = False
    if not leader:
        flight["event"].wait()
        return flight["result"]
    result = None
    try:
        result = _resolve_key(user_id, key)
    except Exception as exc:
        logger.warning("chat image url resolve failed key={}: {}", key, exc)
    flight["result"] = result
    flight["event"].set()
    with _INFLIGHT_LOCK:
        if _INFLIGHT.get(key) is flight:
            del _INFLIGHT[key]
    return result


def resolve_image_urls(user_id: int, paths: list[str]) -> list[Optional[dict[str, Any]]]:
    """Resolve ordered presigned results for chat image paths (null per failure)."""
    keys = [workspace_image_key(path) for path in paths]
    unique_keys = list(dict.fromkeys(key for key in keys if key is not None))
    resolved = {}
    if len(unique_keys) == 1:
        resolved[unique_keys[0]] = _resolve_singleflight(user_id, unique_keys[0])
    elif unique_keys:
        workers = min(4, len(unique_keys))
        with ThreadPoolExecutor(max_workers=workers) as executor:
            for key, result in zip(
                unique_keys,
                executor.map(lambda item: _resolve_singleflight(user_id, item), unique_keys),
                strict=True,
            ):
                resolved[key] = result
    return [resolved[key] if key is not None else None for key in keys]
