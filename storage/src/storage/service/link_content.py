"""Shared link content storage service.

Both the API controller and the worker downloader write link `content.md` and
`summary.md` objects through this module so key construction, the 5 MB cap,
tenant sealing, the overwrite guard and title/status updates stay in one place.
"""

import os
from typing import Optional

from storage.service import link as link_service


LINK_CONTENT_MAX_BYTES = 5 * 1024 * 1024

_META_FIELDS = (
    "link_id", "activity_id", "base_url", "title",
    "download_status", "content_key", "summary_content_key",
)


class LinkContentError(Exception):
    """Base error for link content storage."""


class LinkContentTooLarge(LinkContentError):
    pass


class LinkContentUnavailable(LinkContentError):
    pass


class LinkContentInvalidKey(LinkContentError):
    pass


class LinkObjectMissing(Exception):
    pass


class LinkObjectUnavailable(Exception):
    pass


def _s3_bucket() -> str:
    return os.environ.get("Y_AGENT_S3_BUCKET", "")


def is_s3_link_key(content_key: Optional[str]) -> bool:
    """Legacy lifelog/link/ keys and per-tenant lifelog/<user>/link/ keys are S3 objects."""
    from storage.crypto.blob import is_link_object_key
    return is_link_object_key(content_key)


def safe_link_key(content_key: str) -> str:
    if not content_key or content_key.startswith(("/", "~")) or ".." in content_key.split("/"):
        raise LinkContentInvalidKey("Invalid content key")
    return content_key


def encode_link_body(content: str) -> bytes:
    body = content.encode("utf-8")
    if len(body) > LINK_CONTENT_MAX_BYTES:
        raise LinkContentTooLarge("Link content exceeds the 5 MB limit")
    return body


def s3_uri(key: str) -> str:
    return f"s3://{_s3_bucket()}/{key}"


def read_s3_text(key: str) -> str:
    bucket = _s3_bucket()
    if not bucket:
        raise LinkObjectUnavailable()
    import boto3
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        from storage.crypto.blob import open_body

        obj = boto3.client("s3").get_object(Bucket=bucket, Key=key)
        return open_body(key, obj["Body"].read()).decode("utf-8")
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code in {"NoSuchKey", "404", "NotFound"}:
            raise LinkObjectMissing() from exc
        raise LinkObjectUnavailable() from exc
    except (BotoCoreError, UnicodeDecodeError) as exc:
        raise LinkObjectUnavailable() from exc


def put_s3_bytes(key: str, body: bytes, content_type: str = "text/markdown; charset=utf-8") -> None:
    bucket = _s3_bucket()
    if not bucket:
        raise LinkObjectUnavailable()
    import boto3
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        from storage.crypto.blob import seal_body
        boto3.client("s3").put_object(
            Bucket=bucket,
            Key=key,
            Body=seal_body(key, body),
            ContentType=content_type,
        )
    except (ClientError, BotoCoreError) as exc:
        raise LinkObjectUnavailable() from exc


def put_link_object(key: str, content: str, content_type: str = "text/markdown; charset=utf-8") -> None:
    if not is_s3_link_key(key):
        raise LinkContentInvalidKey("Invalid content key")
    body = encode_link_body(content)
    try:
        put_s3_bytes(key, body, content_type=content_type)
    except LinkObjectUnavailable as exc:
        raise LinkContentUnavailable("Link content storage is temporarily unavailable") from exc


def list_s3_keys(prefix: str) -> list[str]:
    bucket = _s3_bucket()
    if not bucket:
        raise LinkObjectUnavailable()
    import boto3
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        client = boto3.client("s3")
        paginator = client.get_paginator("list_objects_v2")
        keys: list[str] = []
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for item in page.get("Contents") or []:
                key = item.get("Key")
                if key:
                    keys.append(key)
        return keys
    except (ClientError, BotoCoreError) as exc:
        raise LinkObjectUnavailable() from exc


def link_meta(obj) -> dict:
    if obj is None:
        return {}
    if isinstance(obj, dict):
        data = obj
    elif hasattr(obj, "to_dict"):
        data = obj.to_dict()
    else:
        data = {name: getattr(obj, name, None) for name in _META_FIELDS}
    return {
        name: data.get(name)
        for name in _META_FIELDS
        if data.get(name) is not None
    }


def reused_payload(meta: dict) -> dict:
    payload = link_meta(meta)
    payload["reused"] = True
    key = payload.get("content_key")
    if key and is_s3_link_key(key):
        payload["s3_uri"] = s3_uri(key)
    return payload


def existing_content_meta(
    user_id: int,
    link_id: Optional[str],
    activity_id: Optional[str],
    url: Optional[str],
) -> Optional[dict]:
    """Existing content that the overwrite guard protects, if any."""
    video_id = link_service.extract_youtube_video_id(url) if url else None
    if video_id:
        found = link_service.find_youtube_link(user_id, video_id)
        if found and found.get("content_key"):
            return reused_payload(found)
    if activity_id:
        activity = link_service.get_link(user_id, activity_id)
        meta = link_meta(activity)
        if meta.get("link_id") is None and link_id:
            meta["link_id"] = link_id
        if meta.get("content_key"):
            return reused_payload(meta)
    if link_id:
        key = link_service.get_content_key_for_url(link_id, url, user_id=user_id)
        entity = link_service.get_link_by_id(link_id, user_id=user_id)
        meta = link_meta(entity)
        meta["link_id"] = meta.get("link_id") or link_id
        if key:
            meta["content_key"] = key
            return reused_payload(meta)
        if meta.get("content_key"):
            return reused_payload(meta)
    return None


def write_link_content_object(
    user_id: int,
    *,
    link_id: str,
    activity_id: Optional[str] = None,
    url: Optional[str] = None,
    content: str,
    force: bool = False,
) -> dict:
    """Write content.md to S3 with the shared overwrite guard, without DB writes.

    Returns {"content_key", "reused", "title"}; the terminal DB commit happens
    separately in `link_download_task.mark_done`.
    """
    if not force:
        existing = existing_content_meta(user_id, link_id, activity_id, url)
        if existing:
            return {
                "content_key": existing.get("content_key"),
                "reused": True,
                "title": existing.get("title"),
            }
    key = link_service.build_content_key(link_id, activity_id, user_id=user_id)
    put_link_object(key, content)
    return {"content_key": key, "reused": False, "title": None}


def save_content_meta(
    user_id: int,
    *,
    url: Optional[str] = None,
    link_id: Optional[str] = None,
    activity_id: Optional[str] = None,
    content_key: Optional[str] = None,
    content: Optional[str] = None,
    summary_content_key: Optional[str] = None,
    title: Optional[str] = None,
    download_status: Optional[str] = None,
    force: bool = False,
) -> dict:
    """Store content/summary metadata with the shared overwrite guard.

    Raises LinkContentInvalidKey / LinkContentTooLarge / LinkContentUnavailable
    for invalid keys, oversized payloads and storage failures.
    """
    requested_activity_id = activity_id
    if content is not None and not force:
        existing = existing_content_meta(user_id, link_id, requested_activity_id, url)
        if existing:
            if link_id or requested_activity_id:
                link_service.update_download_status(
                    link_id or existing.get("link_id"),
                    download_status or "done",
                    content_key=existing.get("content_key"),
                    url=url,
                    activity_id=requested_activity_id,
                    user_id=user_id,
                )
            return existing
    if not link_id:
        if url:
            import time
            link = link_service.add_link(
                user_id, url, title=title, timestamp=int(time.time() * 1000),
            )
            link_id = link.link_id
            activity_id = activity_id or link.activity_id
        else:
            raise ValueError("link_id or url required")
    wrote_key = None
    if content is not None:
        wrote_key = link_service.build_content_key(link_id, requested_activity_id, user_id=user_id)
        put_link_object(wrote_key, content)
        link_service.update_download_status(
            link_id, download_status or "done", content_key=wrote_key, url=url,
            activity_id=requested_activity_id, user_id=user_id,
        )
    elif content_key or download_status:
        link_service.update_download_status(
            link_id, download_status or "done", content_key=content_key, url=url,
            activity_id=requested_activity_id, user_id=user_id,
        )
    if summary_content_key:
        target = activity_id if activity_id else link_id
        link_service.update_summary_content_key(
            target, summary_content_key, is_activity=bool(activity_id),
        )
    if title:
        link_service.update_link_title(link_id, title)
    if activity_id:
        updated = link_service.get_link(user_id, activity_id)
        payload = updated.to_dict() if updated else {"link_id": link_id, "activity_id": activity_id}
    else:
        entity = link_service.get_link_by_id(link_id, user_id=user_id)
        payload = {
            "link_id": entity.link_id if entity else link_id,
            "base_url": entity.base_url if entity else None,
            "title": entity.title if entity else title,
            "download_status": entity.download_status if entity else download_status,
            "content_key": entity.content_key if entity else content_key,
            "summary_content_key": entity.summary_content_key if entity else summary_content_key,
        }
    if wrote_key:
        payload["content_key"] = wrote_key
        payload["s3_uri"] = s3_uri(wrote_key)
    if content is not None:
        payload["reused"] = False
    return payload
