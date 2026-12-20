"""Link service."""

import time
from typing import List, Optional
from storage.entity.dto import LinkActivity, LinkSummary
from storage.repository import link as link_repo
from storage.service import tag as tag_service

# Canonical relative path under Y_AGENT_HOME for link archive files.
# New writes use lifelog/link/; existing DB rows under links/ remain valid until data is moved.
LINK_STORAGE_PREFIX = "lifelog/link"


def link_prefix(user_id: Optional[int]) -> str:
    """Tenant-wrapped link storage prefix (public helper for sibling link data)."""
    if user_id is None:
        return LINK_STORAGE_PREFIX
    from storage.crypto.tenant import encryption_active
    from storage.database.base import get_db
    with get_db() as session:
        if not encryption_active(session, user_id):
            return LINK_STORAGE_PREFIX
    return f"lifelog/{int(user_id)}/link"


def build_content_key(link_id: str, activity_id: Optional[str] = None, user_id: Optional[int] = None) -> str:
    """Relative content_key for a link (and optional per-activity content)."""
    prefix = link_prefix(user_id)
    if activity_id:
        return f"{prefix}/{link_id}/{activity_id}/content.md"
    return f"{prefix}/{link_id}/content.md"


def build_summary_key(link_id: str, activity_id: Optional[str] = None, user_id: Optional[int] = None) -> str:
    """Relative summary_content_key for a link (and optional per-activity summary)."""
    prefix = link_prefix(user_id)
    if activity_id:
        return f"{prefix}/{link_id}/{activity_id}/summary.md"
    return f"{prefix}/{link_id}/summary.md"


def add_link(
    user_id: int,
    url: str,
    title: Optional[str] = None,
    timestamp: Optional[int] = None,
    published_at: Optional[int] = None,
) -> LinkActivity:
    if not timestamp:
        timestamp = int(time.time() * 1000)
    return link_repo.save_link(user_id, url, title, timestamp, published_at=published_at)


def add_links_batch(user_id: int, links: List[dict]) -> int:
    """Batch add links from dicts with url, title, timestamp. Returns count."""
    return link_repo.save_links_batch(user_id, links)


def add_link_rss(
    user_id: int,
    url: str,
    title: Optional[str],
    timestamp: int,
    published_at: Optional[int],
    source_feed_id: Optional[str],
    reuse_link_id: Optional[str] = None,
    thread_id: Optional[str] = None,
    post_order: Optional[int] = None,
) -> tuple[LinkActivity, bool]:
    """Idempotent RSS ingest: at most one RSS activity per (user_id, link).

    Returns (activity, created). `created` is True only when a new activity row was
    inserted. An existing row is reused only when it is already source='rss';
    a blank-source visit is not relabeled. The reused row keeps its source_feed_id.
    `thread_id` / `post_order` are X thread metadata and overwrite when provided.
    """
    dto, created = link_repo.save_link_rss(
        user_id, url, title, timestamp,
        published_at=published_at, source_feed_id=source_feed_id,
        reuse_link_id=reuse_link_id,
        thread_id=thread_id, post_order=post_order,
    )
    if created and dto.download_status is None:
        from storage.service import link_download as link_download_service
        link_download_service.enqueue_rss_task(user_id, dto)
    return dto, created


def find_rss_links_by_host_slug(base_url: str, user_id: Optional[int] = None):
    return link_repo.find_rss_links_by_host_slug(base_url, user_id)


def add_link_fetch(
    user_id: int,
    url: str,
    title: Optional[str],
    timestamp: int,
) -> LinkActivity:
    """Record an interactive `y link fetch` visit (source='fetch'); five-minute repeats skip."""
    return link_repo.save_link_fetch(user_id, url, title, timestamp)


def upsert_link_info(
    url: str,
    title: Optional[str] = None,
    published_at: Optional[int] = None,
    source: Optional[str] = None,
    source_feed_id: Optional[str] = None,
) -> None:
    """Upsert LinkEntity only (no activity row). Used by RSS for idempotent refresh."""
    link_repo.upsert_link_info(
        url, title=title, published_at=published_at,
        source=source, source_feed_id=source_feed_id,
    )


def get_link(user_id: int, activity_id: str) -> Optional[LinkActivity]:
    return link_repo.get_link(user_id, activity_id)


def list_rss_activities_created_between(user_id: int, start_ms: int, end_ms: int) -> List[LinkActivity]:
    """RSS activities by ingest time in the half-open [start_ms, end_ms) window."""
    return link_repo.list_rss_activities_created_between(user_id, start_ms, end_ms)


def list_links(
    user_id: int,
    query: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    order: str = "desc",
    link_ids: Optional[List[str]] = None,
    activity_ids: Optional[List[str]] = None,
    downloaded: Optional[bool] = None,
    source_feed_id: Optional[str] = None,
    source: Optional[str] = None,
    on: Optional[str] = None,
    from_: Optional[str] = None,
    to: Optional[str] = None,
    created_on: Optional[str] = None,
    created_from: Optional[str] = None,
    created_to: Optional[str] = None,
    updated_on: Optional[str] = None,
    updated_from: Optional[str] = None,
    updated_to: Optional[str] = None,
    tag: Optional[str] = None,
    tz: Optional[str] = None,
    download_status: Optional[str] = None,
) -> List[LinkActivity]:
    return link_repo.list_links(
        user_id, query=query,
        limit=limit, offset=offset, link_ids=link_ids,
        order=order,
        activity_ids=activity_ids, downloaded=downloaded,
        download_status=download_status,
        source_feed_id=source_feed_id,
        source=source,
        on=on, from_=from_, to=to,
        created_on=created_on, created_from=created_from, created_to=created_to,
        updated_on=updated_on, updated_from=updated_from, updated_to=updated_to,
        tag=tag,
        tz=tz,
    )


def list_links_page(
    user_id: int,
    *,
    query: Optional[str] = None,
    page: int = 1,
    page_size: int = 50,
    order: str = "desc",
    link_ids: Optional[List[str]] = None,
    activity_ids: Optional[List[str]] = None,
    downloaded: Optional[bool] = None,
    download_status: Optional[str] = None,
    source_feed_id: Optional[str] = None,
    source: Optional[str] = None,
    on: Optional[str] = None,
    from_: Optional[str] = None,
    to: Optional[str] = None,
    created_on: Optional[str] = None,
    created_from: Optional[str] = None,
    created_to: Optional[str] = None,
    updated_on: Optional[str] = None,
    updated_from: Optional[str] = None,
    updated_to: Optional[str] = None,
    tag: Optional[str] = None,
    tz: Optional[str] = None,
) -> dict:
    return link_repo.list_links_page(
        user_id, query=query, page=page, page_size=page_size,
        order=order, link_ids=link_ids, activity_ids=activity_ids,
        downloaded=downloaded, download_status=download_status,
        source_feed_id=source_feed_id, source=source,
        on=on, from_=from_, to=to,
        created_on=created_on, created_from=created_from, created_to=created_to,
        updated_on=updated_on, updated_from=updated_from, updated_to=updated_to,
        tag=tag, tz=tz,
    )


def get_link_analytics(
    user_id: int,
    from_: Optional[str] = None,
    to: Optional[str] = None,
    tz: Optional[str] = None,
    source: Optional[str] = None,
) -> dict:
    return link_repo.get_link_analytics(user_id, from_=from_, to=to, tz=tz, source=source)


def list_link_summaries(
    user_id: int,
    query: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    on: Optional[str] = None,
    from_: Optional[str] = None,
    to: Optional[str] = None,
) -> List[LinkSummary]:
    return link_repo.list_link_summaries(
        user_id, query=query,
        limit=limit, offset=offset,
        on=on, from_=from_, to=to,
    )


def get_link_by_id(link_id: str, *, user_id: Optional[int] = None):
    """Get a LinkEntity by link_id (owner-scoped when user_id is given)."""
    entities = link_repo.get_links_by_ids([link_id], user_id=user_id)
    return entities[0] if entities else None


def resolve_url(user_id: int, url: str) -> dict:
    """Resolve a URL to its link library entry for this user."""
    return link_repo.resolve_url(user_id, url)


def extract_youtube_video_id(url: str) -> Optional[str]:
    """Extract a YouTube video ID from any supported URL form."""
    return link_repo.extract_youtube_video_id(url)


def strip_query(url: str) -> str:
    """Canonical URL base: strip query/fragment, keeping WeChat identity."""
    return link_repo.strip_query(url)


def is_query_identity_url(url: str) -> bool:
    """True when URL identity lives in its canonical query (WeChat long links)."""
    return link_repo.is_query_identity_url(url)


def canonical_youtube_url(url: str) -> str:
    """Canonical `https://youtu.be/<id>` for video URLs; `/shorts/<id>` stays unchanged."""
    video_id = link_repo.extract_youtube_video_id(url)
    if not video_id:
        return url
    from urllib.parse import urlsplit
    if urlsplit(url).path.startswith('/shorts/'):
        return url
    return f"https://youtu.be/{video_id}"


def find_youtube_link(user_id: int, video_id: str) -> Optional[dict]:
    """Find this owner's existing link/content for a YouTube video ID."""
    return link_repo.find_youtube_link(user_id, video_id)


def delete_link(user_id: int, activity_id: str) -> bool:
    deleted = link_repo.delete_link(user_id, activity_id)
    if deleted:
        tag_service.delete_for_entity(user_id, "link", activity_id)
    return deleted


def request_downloads(urls: List[str], user_id: Optional[int] = None) -> List[dict]:
    """For each URL: upsert LinkEntity if needed, set download_status='pending',
    reset crawl_fail_count, and create/reuse the queued download task.
    Returns list of {link_id, base_url, url, download_status, is_activity_level, task_id}."""
    from storage.service import link_download as link_download_service

    results = []
    for url in urls:
        info = link_repo.upsert_link_for_download(url, user_id=user_id)
        info['url'] = url
        if user_id is not None:
            task = link_download_service.enqueue_request_task(user_id, info)
            info['task_id'] = task['task_id'] if task else None
        else:
            info['task_id'] = None
        results.append(info)
    return results


def mark_download_pending(
    link_id: str,
    *,
    activity_id: Optional[str] = None,
    user_id: Optional[int] = None,
) -> bool:
    """Set the unit pending and reset crawl_fail_count so the batch picks it."""
    return link_repo.mark_download_pending(
        link_id, activity_id=activity_id, user_id=user_id,
    )


def update_download_status(
    link_id: str,
    status: str,
    content_key: Optional[str] = None,
    url: Optional[str] = None,
    *,
    activity_id: Optional[str] = None,
    user_id: Optional[int] = None,
):
    """Update download status for a link or activity unit.

    An explicit activity_id updates that activity by ID; otherwise a query URL
    differs from base_url and updates matching activities, else the link row.
    """
    if activity_id:
        link_repo.update_link_activity_download_status_by_id(
            user_id, activity_id, status, content_key=content_key,
        )
        return
    if url is not None:
        url = url.split('#')[0]  # strip fragment
        base_url = link_repo.strip_query(url)
        if url != base_url and not link_repo.is_query_identity_url(url):
            link_repo.update_link_activity_download_status(
                url, status, content_key=content_key, user_id=user_id, link_id=link_id,
            )
            return
    link_repo.update_link_download_status(
        link_id, status, content_key=content_key, user_id=user_id,
    )


def update_summary_content_key(link_id_or_activity_id: str, key: str, *, is_activity: bool):
    """Update summary_content_key at link or activity level."""
    if is_activity:
        link_repo.update_link_activity_summary_content_key(link_id_or_activity_id, key)
    else:
        link_repo.update_link_summary_content_key(link_id_or_activity_id, key)


def get_content_key_for_url(
    link_id: str,
    url: Optional[str] = None,
    *,
    user_id: Optional[int] = None,
) -> Optional[str]:
    """Get content_key, checking activity-level first if url has query params."""
    if url:
        fragless = url.split('#')[0]
        base_url = link_repo.strip_query(fragless)
        if fragless != base_url and not link_repo.is_query_identity_url(fragless):
            key = link_repo.get_activity_content_key(url, user_id=user_id, link_id=link_id)
            if key:
                return key
    entity = get_link_by_id(link_id, user_id=user_id)
    if entity and entity.content_key:
        return entity.content_key
    return None


def get_content_key_by_activity_id(activity_id: str) -> Optional[str]:
    """Get content_key by activity_id. Checks activity-level first, then link-level."""
    return link_repo.get_content_key_by_activity_id(activity_id)


def update_link_title(link_id: str, title: str):
    """Update title for a link."""
    link_repo.update_link_title(link_id, title)


def trigger_batch_download() -> None:
    """Fire one extra batch_download_links run (async).

    `pipeline_lock` inside the step dedupes concurrent runs, so this is a
    fire-and-forget nudge for low-latency UX on user-clicked downloads.
    """
    import json
    import os
    payload = {"task_type": "trigger_batch_download"}

    queue_url = os.environ.get("SQS_QUEUE_URL")
    if queue_url:
        from storage.service.chat import _get_sqs_client
        _get_sqs_client().send_message(
            QueueUrl=queue_url,
            MessageBody=json.dumps(payload),
        )
        return

    from storage.service.chat import _get_celery_app
    _get_celery_app().send_task("worker.tasks.trigger_batch_download")


def _resolve_tagged_links(user_id: int, activity_ids: List[str]) -> dict:
    return {
        link.activity_id: {"id": link.activity_id, "title": link.title or link.base_url}
        for link in link_repo.get_links_by_activity_ids(user_id, activity_ids)
    }


tag_service.register_resolver("link", _resolve_tagged_links)
