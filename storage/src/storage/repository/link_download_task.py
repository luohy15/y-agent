"""Link download task rows, pure status/error helpers, and transitions.

One row per unit: `(user_id, link_id, activity_id)` where `activity_id IS NULL`
for link-level downloads and a query-URL activity id for activity-level ones.
Retries reuse the row and increment `attempts`. `link.download_status` /
`link_activity.download_status` stay the single source for list icons and the
dashboard; transitions here keep them in sync.
"""

import re
from datetime import datetime, timezone
from typing import List, Optional, Tuple

from sqlalchemy import func

from storage.database.base import get_db
from storage.entity.link import LinkEntity, LinkActivityEntity
from storage.entity.link_download_task import LinkDownloadTaskEntity
from storage.util import format_utc_iso8601, generate_long_id, get_utc_iso8601_timestamp

TASK_STATUSES = ("queued", "downloading", "done", "failed", "canceled")
ACTIVE_STATUSES = ("queued", "downloading")
TERMINAL_STATUSES = ("done", "failed", "canceled")
STATUS_FILTERS = ("all", "active", "queued", "downloading", "failed", "done", "canceled")
ERROR_CODES = (
    "timeout", "http", "auth", "blocked", "parse",
    "too_large", "source_api", "network", "interrupted", "unknown",
)
STALE_LEASE_SECONDS = 900
PAGE_SIZE_DEFAULT = 25
PAGE_SIZE_MAX = 200


def _normalize_source(source: Optional[str]) -> str:
    return "rss" if (source or "").strip().lower() == "rss" else "manual"


def truncate_error_detail(detail: Optional[str], limit: int = 300) -> str:
    if not detail:
        return ""
    return str(detail).strip()[:limit]


def normalize_download_error(detail: Optional[str]) -> Tuple[str, str]:
    """Map a raw fetch/worker error string to `(error_code, detail <= 300 chars)`."""
    raw = (detail or "").strip()
    truncated = raw[:300]
    if not raw:
        return "unknown", truncated
    text = raw.lower()
    if any(token in text for token in (
        "5 mb limit", "exceeds the 5 mb", "too large", "payload too large",
        "file too large", "size limit", "cookie_too_large",
        "cookie payload too large", "cookies and/or headers length",
    )):
        return "too_large", truncated
    if any(token in text for token in (
        "credentials not configured", "oxylabs_username", "oxylabs_password",
        "not configured", "unauthorized", "authentication failed",
        "invalid api key", "api key missing", "401", "login_cookie_missing",
        "login cookie missing", "cookie_missing", "bilibili login cookie",
        "cookie invalid", "invalid cookie", "cookie expired", "-101",
    )):
        return "auth", truncated
    if any(token in text for token in (
        "timed out", "timeout", "read timeout", "connect timeout",
    )):
        return "timeout", truncated
    if any(token in text for token in (
        "403", "forbidden", "blocks scraping", "blocked", "robots", "captcha",
        "access denied",
    )):
        return "blocked", truncated
    if any(token in text for token in ("interrupted", "stale task lease", "stale lease")):
        return "interrupted", truncated
    if any(token in text for token in (
        "non-json response", "jsondecodeerror", "json.loads", "expecting value",
        "malformed response", "could not extract", "no caption track",
        "no content in oxylabs", "no results from oxylabs", "parse error",
        "decode error",
    )):
        return "parse", truncated
    if any(token in text for token in (
        "bilibili api error", "subtitle api error", "oxylabs",
        "caption request failed", "api error", "discovery response",
        "extract_failed", "invalid_request",
    )):
        return "source_api", truncated
    if any(token in text for token in (
        "connectionerror", "connection refused", "connection reset",
        "name resolution", "temporary failure", "network", "no route",
        "socket", "remote end closed", "ssh", "host key", "connect",
        "mac_unavailable", "keychain_unavailable", "keychain unavailable",
    )):
        return "network", truncated
    if re.search(r"\b(?:http\s*)?[45]\d\d\b", text) or "httpstatuserror" in text or "status code" in text:
        return "http", truncated
    return "unknown", truncated


def can_cancel(status: Optional[str]) -> bool:
    return status in ACTIVE_STATUSES


def can_retry(status: Optional[str]) -> bool:
    return status in ("failed", "canceled")


def is_terminal(status: Optional[str]) -> bool:
    return status in TERMINAL_STATUSES


def next_attempts(attempts: Optional[int]) -> int:
    """Retry keeps the same row and increments attempts (null counts as 1)."""
    try:
        current = int(attempts or 1)
    except (TypeError, ValueError):
        current = 1
    return max(1, current) + 1


def _parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _iso_to_unix_ms(value: Optional[str]) -> Optional[int]:
    parsed = _parse_iso(value)
    if parsed is None:
        return None
    return int(parsed.timestamp() * 1000)


def is_stale_downloading(
    status: Optional[str],
    started_at: Optional[str],
    now: datetime,
    lease_seconds: int = STALE_LEASE_SECONDS,
) -> bool:
    """A `downloading` task whose lease (started_at older than 900s) expired."""
    if status != "downloading":
        return False
    started = _parse_iso(started_at)
    if started is None:
        return True
    reference = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    return (reference - started).total_seconds() > lease_seconds


def _task_to_dict(row: LinkDownloadTaskEntity, *, content_key: Optional[str] = None) -> dict:
    return {
        "task_id": row.task_id,
        "link_id": row.link_id,
        "activity_id": row.activity_id,
        "url": row.url,
        "title": row.title,
        "source": row.source or "manual",
        "source_feed_id": row.source_feed_id,
        "status": row.status,
        "error_code": row.error_code,
        "error_message": row.error_message,
        "attempts": row.attempts or 1,
        "created_at": row.created_at,
        "created_at_unix": row.created_at_unix,
        "updated_at": row.updated_at,
        "started_at": row.started_at,
        "started_at_unix": _iso_to_unix_ms(row.started_at),
        "finished_at": row.finished_at,
        "finished_at_unix": _iso_to_unix_ms(row.finished_at),
        "content_key": content_key,
        "options": row.options,
    }


def _enrich_tasks(session, rows: List[LinkDownloadTaskEntity]) -> List[dict]:
    if not rows:
        return []
    link_ids = {row.link_id for row in rows if row.link_id}
    links = {}
    if link_ids:
        links = {
            link.link_id: link
            for link in session.query(LinkEntity).filter(LinkEntity.link_id.in_(link_ids)).all()
        }
    activity_ids = {row.activity_id for row in rows if row.activity_id}
    activities = {}
    if activity_ids:
        for activity in session.query(LinkActivityEntity).filter(
            LinkActivityEntity.activity_id.in_(activity_ids),
        ).all():
            activities[(activity.user_id, activity.activity_id)] = activity
    items = []
    for row in rows:
        link = links.get(row.link_id)
        activity = activities.get((row.user_id, row.activity_id)) if row.activity_id else None
        content_key = (
            (activity.content_key if activity else None)
            or (link.content_key if link else None)
        )
        title = row.title or (activity.title if activity else None) or (link.title if link else None)
        source_feed_id = (
            row.source_feed_id
            or (activity.source_feed_id if activity else None)
            or (link.source_feed_id if link else None)
        )
        item = _task_to_dict(row, content_key=content_key)
        item["title"] = title
        item["source_feed_id"] = source_feed_id
        items.append(item)
    return items


def _unit_query(session, user_id: int, link_id: str, activity_id: Optional[str]):
    query = session.query(LinkDownloadTaskEntity).filter(
        LinkDownloadTaskEntity.user_id == user_id,
        LinkDownloadTaskEntity.link_id == link_id,
    )
    if activity_id:
        query = query.filter(LinkDownloadTaskEntity.activity_id == activity_id)
    else:
        query = query.filter(LinkDownloadTaskEntity.activity_id.is_(None))
    return query


def enqueue_task(
    user_id: int,
    *,
    link_id: str,
    activity_id: Optional[str],
    url: str,
    title: Optional[str],
    source: Optional[str],
    source_feed_id: Optional[str],
    options: Optional[dict] = None,
) -> dict:
    """Create or reuse the unit's task row in `queued` for a new request.

    A task that is already queued/downloading keeps its state and attempts; a
    terminal row (done/failed/canceled) reuses the row and increments attempts.
    """
    with get_db() as session:
        row = _unit_query(session, user_id, link_id, activity_id).with_for_update().first()
        if row is None:
            row = LinkDownloadTaskEntity(
                task_id=generate_long_id(),
                user_id=user_id,
                link_id=link_id,
                activity_id=activity_id,
                url=url,
                title=title,
                source=_normalize_source(source),
                source_feed_id=source_feed_id,
                status="queued",
                attempts=1,
                options=options,
            )
            session.add(row)
        else:
            if row.status not in ACTIVE_STATUSES:
                row.attempts = next_attempts(row.attempts)
                row.status = "queued"
                row.error_code = None
                row.error_message = None
                row.started_at = None
                row.finished_at = None
            if url:
                row.url = url
            if title:
                row.title = title
            row.source = _normalize_source(source)
            row.options = options
            if source_feed_id:
                row.source_feed_id = source_feed_id
        session.flush()
        return _task_to_dict(row)


def _set_unit_download_status(
    session,
    user_id: int,
    link_id: str,
    activity_id: Optional[str],
    status: str,
) -> None:
    if activity_id:
        activities = (
            session.query(LinkActivityEntity)
            .filter_by(user_id=user_id, activity_id=activity_id)
            .all()
        )
        for activity in activities:
            activity.download_status = status
        return
    link = session.query(LinkEntity).filter_by(link_id=link_id).first()
    if link is not None:
        link.download_status = status


def mark_downloading(
    user_id: int,
    *,
    link_id: str,
    activity_id: Optional[str],
    url: str,
    title: Optional[str],
    source: Optional[str],
    source_feed_id: Optional[str],
    options: Optional[dict] = None,
) -> Optional[dict]:
    """Move the unit's task to `downloading`; creates the row if absent.

    The link/activity `downloading` status is written in the same transaction
    under the task row lock, so a concurrent cancel either sees `canceled`
    here (and this returns None without touching link status) or restores the
    link status after this commit. It can no longer be overwritten back to
    `downloading` after a cancel.
    Returns None when the row is `canceled` so a canceled unit is never revived.
    """
    with get_db() as session:
        row = _unit_query(session, user_id, link_id, activity_id).with_for_update().first()
        now_iso = get_utc_iso8601_timestamp()
        if row is None:
            row = LinkDownloadTaskEntity(
                task_id=generate_long_id(),
                user_id=user_id,
                link_id=link_id,
                activity_id=activity_id,
                url=url,
                title=title,
                source=_normalize_source(source),
                source_feed_id=source_feed_id,
                status="downloading",
                attempts=1,
                started_at=now_iso,
                options=options,
            )
            session.add(row)
        else:
            if row.status == "canceled":
                return None
            if row.status in TERMINAL_STATUSES:
                row.attempts = next_attempts(row.attempts)
            row.status = "downloading"
            row.started_at = now_iso
            row.finished_at = None
            row.error_code = None
            row.error_message = None
            if url:
                row.url = url
            if title:
                row.title = title
            row.source = _normalize_source(source)
            if options is not None:
                row.options = options
            if source_feed_id:
                row.source_feed_id = source_feed_id
        _set_unit_download_status(session, user_id, link_id, activity_id, "downloading")
        session.flush()
        return _task_to_dict(row)


def get_task(user_id: int, task_id: str) -> Optional[dict]:
    with get_db() as session:
        row = session.query(LinkDownloadTaskEntity).filter_by(user_id=user_id, task_id=task_id).first()
        if row is None:
            return None
        return _enrich_tasks(session, [row])[0]


def get_task_status(user_id: int, task_id: str) -> Optional[str]:
    with get_db() as session:
        row = session.query(LinkDownloadTaskEntity).filter_by(user_id=user_id, task_id=task_id).first()
        return row.status if row else None


def is_run_active(user_id: int, task_id: str, started_at: Optional[str]) -> bool:
    """True only while the task is still the `downloading` run that started at `started_at`."""
    with get_db() as session:
        row = session.query(LinkDownloadTaskEntity).filter_by(user_id=user_id, task_id=task_id).first()
        if row is None or row.status != "downloading":
            return False
        return row.started_at == started_at


def mark_done(
    user_id: int,
    task_id: str,
    started_at: Optional[str] = None,
    title: Optional[str] = None,
) -> bool:
    with get_db() as session:
        row = (
            session.query(LinkDownloadTaskEntity)
            .filter_by(user_id=user_id, task_id=task_id)
            .with_for_update()
            .first()
        )
        if row is None or row.status == "canceled":
            return False
        if started_at is not None and row.started_at != started_at:
            return False
        row.status = "done"
        row.error_code = None
        row.error_message = None
        if title:
            row.title = title
        row.finished_at = get_utc_iso8601_timestamp()
        return True


def mark_failed(
    user_id: int,
    task_id: str,
    error_code: str,
    error_message: Optional[str],
    started_at: Optional[str] = None,
) -> bool:
    """Move the run to `failed`, writing link/activity status and fail count.

    The link/activity `failed` status and the link `crawl_fail_count` bump are
    written in the same transaction under the task row lock, so a concurrent
    retry that already committed `queued` (and reset the link to `pending`
    with count 0) is never overwritten back to `failed`. Returns False when
    the run is no longer the active `downloading` run.
    """
    with get_db() as session:
        row = (
            session.query(LinkDownloadTaskEntity)
            .filter_by(user_id=user_id, task_id=task_id)
            .with_for_update()
            .first()
        )
        if row is None or row.status == "canceled":
            return False
        if started_at is not None and row.started_at != started_at:
            return False
        row.status = "failed"
        row.error_code = error_code
        row.error_message = error_message
        row.finished_at = get_utc_iso8601_timestamp()
        _set_unit_download_status(
            session, row.user_id, row.link_id, row.activity_id, "failed",
        )
        link = session.query(LinkEntity).filter_by(link_id=row.link_id).first()
        if link is not None:
            link.crawl_fail_count = (link.crawl_fail_count or 0) + 1
        return True


def list_tasks(
    user_id: int,
    status: Optional[str] = None,
    page: int = 1,
    page_size: int = PAGE_SIZE_DEFAULT,
) -> dict:
    if page < 1:
        raise ValueError("page must be >= 1")
    if page_size < 1 or page_size > PAGE_SIZE_MAX:
        raise ValueError(f"page_size must be between 1 and {PAGE_SIZE_MAX}")
    normalized = (status or "all").strip().lower() or "all"
    if normalized not in STATUS_FILTERS:
        raise ValueError(f"Unsupported status: {status!r}")
    with get_db() as session:
        status_rows = (
            session.query(LinkDownloadTaskEntity.status, func.count(LinkDownloadTaskEntity.task_id))
            .filter(LinkDownloadTaskEntity.user_id == user_id)
            .group_by(LinkDownloadTaskEntity.status)
            .all()
        )
        by_status = {name: int(count or 0) for name, count in status_rows}
        counts = {
            "all": sum(by_status.values()),
            "active": by_status.get("queued", 0) + by_status.get("downloading", 0),
            "failed": by_status.get("failed", 0),
            "done": by_status.get("done", 0),
            "canceled": by_status.get("canceled", 0),
        }
        query = session.query(LinkDownloadTaskEntity).filter_by(user_id=user_id)
        if normalized == "active":
            query = query.filter(LinkDownloadTaskEntity.status.in_(ACTIVE_STATUSES))
        elif normalized != "all":
            query = query.filter(LinkDownloadTaskEntity.status == normalized)
        total = int(query.with_entities(func.count(LinkDownloadTaskEntity.task_id)).scalar() or 0)
        total_pages = (total + page_size - 1) // page_size if total else 0
        items = []
        if (page - 1) * page_size < total:
            rows = (
                query.order_by(
                    LinkDownloadTaskEntity.created_at_unix.desc(),
                    LinkDownloadTaskEntity.task_id.desc(),
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
                .all()
            )
            items = _enrich_tasks(session, rows)
        return {
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
            "items": items,
            "counts": counts,
        }


def _restore_canceled_link_status(session, row: LinkDownloadTaskEntity) -> None:
    link = session.query(LinkEntity).filter_by(link_id=row.link_id).first()
    if row.activity_id:
        activity = (
            session.query(LinkActivityEntity)
            .filter_by(user_id=row.user_id, activity_id=row.activity_id)
            .first()
        )
        if activity is None:
            return
        has_content = bool(activity.content_key or (link.content_key if link else None))
        activity.download_status = "done" if has_content else None
        return
    if link is None:
        return
    if link.content_key:
        link.download_status = "done"
    elif link.source == "rss":
        # NULL + source='rss' is the RSS auto-download sentinel; 'canceled' is
        # outside the pending filter and still reads as not_downloaded.
        link.download_status = "canceled"
    else:
        link.download_status = None


def cancel_task(user_id: int, task_id: str) -> Tuple[str, Optional[dict]]:
    with get_db() as session:
        row = (
            session.query(LinkDownloadTaskEntity)
            .filter_by(user_id=user_id, task_id=task_id)
            .with_for_update()
            .first()
        )
        if row is None:
            return "not_found", None
        if not can_cancel(row.status):
            return "not_cancellable", _task_to_dict(row)
        row.status = "canceled"
        row.finished_at = get_utc_iso8601_timestamp()
        _restore_canceled_link_status(session, row)
        session.flush()
        return "ok", _enrich_tasks(session, [row])[0]


def retry_task(user_id: int, task_id: str) -> Tuple[str, Optional[dict]]:
    with get_db() as session:
        row = (
            session.query(LinkDownloadTaskEntity)
            .filter_by(user_id=user_id, task_id=task_id)
            .with_for_update()
            .first()
        )
        if row is None:
            return "not_found", None
        if not can_retry(row.status):
            return "not_retryable", _task_to_dict(row)
        row.attempts = next_attempts(row.attempts)
        row.status = "queued"
        row.error_code = None
        row.error_message = None
        row.started_at = None
        row.finished_at = None
        link = session.query(LinkEntity).filter_by(link_id=row.link_id).first()
        if link is not None:
            link.crawl_fail_count = 0
        if row.activity_id:
            activities = (
                session.query(LinkActivityEntity)
                .filter_by(user_id=row.user_id, activity_id=row.activity_id)
                .all()
            )
            for activity in activities:
                activity.download_status = "pending"
        elif link is not None:
            link.download_status = "pending"
        session.flush()
        return "ok", _enrich_tasks(session, [row])[0]


def clear_finished_tasks(user_id: int) -> int:
    with get_db() as session:
        deleted = (
            session.query(LinkDownloadTaskEntity)
            .filter(
                LinkDownloadTaskEntity.user_id == user_id,
                LinkDownloadTaskEntity.status.in_(("done", "canceled")),
            )
            .delete(synchronize_session=False)
        )
        return int(deleted or 0)


def recover_stale_tasks(
    max_age_seconds: int = STALE_LEASE_SECONDS,
    now: Optional[datetime] = None,
) -> int:
    """Mark `downloading` tasks past lease as failed/interrupted and sync link status.

    Each candidate is re-read with a row lock and the `downloading` status
    condition, so a concurrent cancel or retry that already committed
    `canceled`/`queued` is never overwritten back to `failed`.
    """
    reference = now or datetime.now(timezone.utc)
    finished_at = format_utc_iso8601(reference) if reference.tzinfo else get_utc_iso8601_timestamp()
    recovered = 0
    with get_db() as session:
        candidate_ids = [
            task_id
            for (task_id,) in (
                session.query(LinkDownloadTaskEntity.task_id)
                .filter(LinkDownloadTaskEntity.status == "downloading")
                .all()
            )
        ]
        for task_id in candidate_ids:
            row = (
                session.query(LinkDownloadTaskEntity)
                .filter(
                    LinkDownloadTaskEntity.task_id == task_id,
                    LinkDownloadTaskEntity.status == "downloading",
                )
                .populate_existing()
                .with_for_update()
                .first()
            )
            if row is None:
                continue
            if not is_stale_downloading(row.status, row.started_at, reference, max_age_seconds):
                continue
            row.status = "failed"
            row.error_code = "interrupted"
            row.error_message = "Download interrupted (stale download task lease)"
            row.finished_at = finished_at
            _set_unit_download_status(
                session, row.user_id, row.link_id, row.activity_id, "failed",
            )
            recovered += 1
    return recovered
