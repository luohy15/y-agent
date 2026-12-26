"""CloudFront signed URL helpers shared by private CDN delivery (todo 5057, 5069).

The private workspace bucket is served through one CloudFront distribution with
OAC and a key group. Both chat images and file delivery sign per-object GET
URLs with the same SSM-backed private key; neither makes the bucket public.
"""

from datetime import datetime, timedelta, timezone
import os
import threading
from typing import Any, Optional
from urllib.parse import quote

from loguru import logger

PRESIGN_EXPIRES_IN = 3600
CDN_DOMAIN_ENV = "Y_AGENT_CHAT_IMAGE_CDN_DOMAIN"
CDN_KEY_PAIR_ID_ENV = "Y_AGENT_CHAT_IMAGE_CDN_KEY_PAIR_ID"
CDN_PRIVATE_KEY_PARAMETER_ENV = "Y_AGENT_CHAT_IMAGE_CDN_PRIVATE_KEY_PARAMETER"

_SSM_CLIENT = None
_SSM_CLIENT_LOCK = threading.Lock()
_CDN_PRIVATE_KEY_CACHE: dict[str, Any] = {}
_CDN_PRIVATE_KEY_LOCK = threading.Lock()


def _ssm_client():
    global _SSM_CLIENT
    if _SSM_CLIENT is None:
        with _SSM_CLIENT_LOCK:
            if _SSM_CLIENT is None:
                import boto3

                _SSM_CLIENT = boto3.client("ssm")
    return _SSM_CLIENT


def cdn_domain() -> str:
    raw = os.environ.get(CDN_DOMAIN_ENV, "").strip()
    if raw.startswith("https://"):
        raw = raw[len("https://"):]
    return raw.rstrip("/")


def cdn_private_key(parameter: str, *, log_context: str = "chat image"):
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
        raise ValueError(f"{log_context} CloudFront private key is not RSA")
    with _CDN_PRIVATE_KEY_LOCK:
        _CDN_PRIVATE_KEY_CACHE[parameter] = key
    return key


def signed_cloudfront_url(
    key: str,
    *,
    log_context: str = "chat image",
    expires_in: int = PRESIGN_EXPIRES_IN,
) -> Optional[str]:
    domain = cdn_domain()
    key_pair_id = os.environ.get(CDN_KEY_PAIR_ID_ENV, "").strip()
    parameter = os.environ.get(CDN_PRIVATE_KEY_PARAMETER_ENV, "").strip()
    if not domain or not key_pair_id or not parameter:
        logger.warning("{} CloudFront sign skipped (unconfigured) key={}", log_context, key)
        return None
    try:
        from botocore.signers import CloudFrontSigner
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding

        private_key = cdn_private_key(parameter, log_context=log_context)

        def rsa_signer(message: bytes) -> bytes:
            return private_key.sign(message, padding.PKCS1v15(), hashes.SHA1())

        resource = f"https://{domain}/{quote(key, safe='/')}"
        signer = CloudFrontSigner(key_pair_id, rsa_signer)
        return signer.generate_presigned_url(
            resource,
            date_less_than=datetime.now(timezone.utc) + timedelta(seconds=expires_in),
        )
    except Exception as exc:
        logger.warning("{} CloudFront sign failed key={}: {}", log_context, key, exc)
        return None
