"""Function-based link repository using SQLAlchemy sessions."""

import os
import re
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time as dt_time, timedelta, timezone
from typing import Callable, List, Optional, Set, Tuple
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import Float, and_, cast, func, or_
from sqlalchemy.exc import IntegrityError
from loguru import logger

from storage.entity.link import LinkEntity, LinkActivityEntity
from storage.entity.link_download_task import LinkDownloadTaskEntity
from storage.entity.entity_tag import EntityTagEntity
from storage.entity.rss_feed import RssFeedEntity
from storage.entity.dto import LinkActivity, LinkSummary
from storage.database.base import get_db
from storage.util import apply_time_filter, generate_id, generate_long_id, mint_link_ids
from storage.crypto.query import match_bidx


def _row_to_dto(activity: LinkActivityEntity, link: LinkEntity) -> LinkActivity:
    return LinkActivity(
        activity_id=activity.activity_id,
        link_id=link.link_id,
        url=activity.url,
        base_url=link.base_url,
        title=activity.title or link.title,
        timestamp=activity.timestamp,
        created_at=activity.created_at if activity.created_at else None,
        updated_at=activity.updated_at if activity.updated_at else None,
        created_at_unix=activity.created_at_unix if activity.created_at_unix else None,
        updated_at_unix=activity.updated_at_unix if activity.updated_at_unix else None,
        download_status=activity.download_status or link.download_status,
        content_key=activity.content_key or link.content_key,
        summary_content_key=activity.summary_content_key or link.summary_content_key,
        source=activity.source,
        source_feed_id=activity.source_feed_id,
        crawl_fail_count=link.crawl_fail_count,
        published_at=link.published_at,
    )


REPEAT_WINDOW_MS = 5 * 60 * 1000
PAGE_SIZE_DEFAULT = 50
PAGE_SIZE_MAX = 200
DOWNLOAD_STATUS_FILTERS = ("done", "failed", "pending", "not_downloaded")
FEED_ATTENTION_STALE_DAYS = 14
DAY_MS = 86400 * 1000


def visit_key(user_id: int, link_id: int) -> Tuple[int, int]:
    """Same-owner + same-link key: five-minute bursts collapse per link."""
    return (user_id, link_id)


def select_new_visits(
    visits: List[dict],
    existing: Optional[dict] = None,
    window_ms: int = REPEAT_WINDOW_MS,
) -> List[dict]:
    """Keep the earliest visit of each same-user/same-link burst.

    `visits` items carry user_id, link_id and timestamp.
    `existing` maps a visit_key to stored timestamps. A visit is skipped when it
    is within `window_ms` of a stored timestamp or of the previous visit in its
    burst; input order is ignored (each key sorts by timestamp).
    """
    existing_map = existing or {}
    grouped: dict = {}
    for index, item in enumerate(visits):
        key = visit_key(item["user_id"], item["link_id"])
        grouped.setdefault(key, []).append((item["timestamp"], index, item))
    selected: List[dict] = []
    for key in sorted(grouped):
        stored = sorted(existing_map.get(key, ()))
        candidates = sorted(grouped[key], key=lambda entry: (entry[0], entry[1]))
        previous_ts: Optional[int] = None
        for timestamp, _index, item in candidates:
            near_stored = any(abs(timestamp - stored_ts) < window_ms for stored_ts in stored)
            near_previous = previous_ts is not None and timestamp - previous_ts < window_ms
            previous_ts = timestamp
            if near_stored or near_previous:
                continue
            selected.append(item)
    return selected


def _validate_page(page: int, page_size: int) -> None:
    if page < 1:
        raise ValueError("page must be >= 1")
    if page_size < 1 or page_size > PAGE_SIZE_MAX:
        raise ValueError(f"page_size must be between 1 and {PAGE_SIZE_MAX}")


def build_page_envelope(total: int, page: int, page_size: int, items: list) -> dict:
    """Build the /api/link/list paginated envelope."""
    _validate_page(page, page_size)
    total_pages = (total + page_size - 1) // page_size if total else 0
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "items": items,
    }


def normalize_download_status(value: Optional[str]) -> str:
    """Map coalesce(activity, link) download_status to the four dashboard buckets."""
    if value in ("done", "failed"):
        return value
    if value in ("pending", "downloading"):
        return "pending"
    return "not_downloaded"


def resolve_tz_name(tz: Optional[str] = None) -> str:
    """Resolve an IANA timezone name: request tz, configured tz, else UTC."""
    from dateutil import tz as dateutil_tz
    for candidate in (tz, os.getenv("Y_AGENT_TIMEZONE")):
        if candidate and dateutil_tz.gettz(candidate) is not None:
            return candidate
    return "UTC"


def _tzinfo(tz_name: str):
    from dateutil import tz as dateutil_tz
    return dateutil_tz.gettz(tz_name) or timezone.utc


def resolve_analytics_range(
    from_: Optional[str],
    to: Optional[str],
    tz_name: str,
) -> dict:
    """Resolve local-date bounds to UTC ms windows; both absent means All.

    A local-date range is inclusive on both ends. `links_added_prev` uses the
    equal-length window immediately before it. Granularity is `day` up to 92
    calendar days, otherwise `week` (ISO weeks, Monday buckets).
    """
    if from_ is None and to is None:
        return {
            "from": None, "to": None, "tz": tz_name, "granularity": None,
            "start_ms": None, "end_ms": None,
            "prev_start_ms": None, "prev_end_ms": None,
        }
    if from_ is None or to is None:
        raise ValueError("from and to must be provided together")
    try:
        from_date = date.fromisoformat(from_)
        to_date = date.fromisoformat(to)
    except ValueError as exc:
        raise ValueError("from and to must be YYYY-MM-DD") from exc
    if from_date > to_date:
        raise ValueError("from must not be after to")
    local_tz = _tzinfo(tz_name)
    start_ms = int(datetime.combine(from_date, dt_time.min, tzinfo=local_tz)
                   .astimezone(timezone.utc).timestamp() * 1000)
    end_ms = int(datetime.combine(to_date + timedelta(days=1), dt_time.min, tzinfo=local_tz)
                 .astimezone(timezone.utc).timestamp() * 1000)
    span_ms = end_ms - start_ms
    span_days = (to_date - from_date).days + 1
    return {
        "from": from_date.isoformat(),
        "to": to_date.isoformat(),
        "tz": tz_name,
        "granularity": "day" if span_days <= 92 else "week",
        "start_ms": start_ms,
        "end_ms": end_ms,
        "prev_start_ms": start_ms - span_ms,
        "prev_end_ms": start_ms,
    }


def fixed_tz_offset_ms(tz_name: str) -> Optional[int]:
    """Constant UTC offset in ms for a no-DST zone (modern era), else None."""
    from zoneinfo import ZoneInfo
    try:
        zone = ZoneInfo(tz_name)
    except Exception:
        return None
    offsets = set()
    for year in range(1992, 2101):
        for month in (1, 4, 7, 10):
            offsets.add(datetime(year, month, 1, tzinfo=timezone.utc).astimezone(zone).utcoffset())
            if len(offsets) > 1:
                return None
    offset = next(iter(offsets))
    return int(offset.total_seconds() * 1000)


def bucket_dates(start_date: date, end_date: date, granularity: str) -> List[str]:
    """Zero-filled bucket keys covering the inclusive local date span."""
    if granularity == "week":
        cursor = start_date - timedelta(days=start_date.weekday())
        end_cursor = end_date - timedelta(days=end_date.weekday())
        step = timedelta(days=7)
    else:
        cursor = start_date
        end_cursor = end_date
        step = timedelta(days=1)
    buckets: List[str] = []
    while cursor <= end_cursor:
        buckets.append(cursor.isoformat())
        cursor += step
    return buckets


def normalize_source_filter(source: Optional[str]) -> Optional[str]:
    if source is None or source in ("", "all"):
        return None
    if source in ("sync", "browser"):
        return "browser"
    if source in ("rss", "fetch"):
        return source
    raise ValueError(f"Unsupported source filter: {source!r}")


def source_filter_values(source: Optional[str]) -> Optional[Tuple[Optional[str], ...]]:
    """SQL source values for an analytics/list source filter."""
    kind = normalize_source_filter(source)
    if kind is None:
        return None
    if kind == "browser":
        return (None, "sync")
    return (kind,)


def source_bucket(source: Optional[str]) -> str:
    """Trend bucket: NULL/sync are browser; rss and fetch stay distinct."""
    if source in ("rss", "fetch"):
        return source
    return "browser"


def build_trend(aggregates, buckets: List[str]) -> List[dict]:
    counts = {bucket: {"rss": 0, "browser": 0, "fetch": 0} for bucket in buckets}
    for bucket, source, count in aggregates:
        if bucket in counts:
            counts[bucket][source_bucket(source)] += int(count)
    return [{"bucket": bucket, **counts[bucket]} for bucket in buckets]


def feed_attention_state(
    feed,
    now_ms: int,
    stale_days: int = FEED_ATTENTION_STALE_DAYS,
) -> dict:
    failures = int(getattr(feed, "fetch_failure_count", 0) or 0)
    last_item_ts = getattr(feed, "last_item_ts", None)
    stale_cutoff = now_ms - stale_days * DAY_MS
    stale = last_item_ts is None or last_item_ts < stale_cutoff
    failing = failures > 0
    days_since = None
    if last_item_ts is not None and last_item_ts > 0 and now_ms >= last_item_ts:
        days_since = (now_ms - last_item_ts) // DAY_MS
    if not stale and not failing:
        return {"needs_attention": False, "reason": None, "days_since_item": days_since}
    return {
        "needs_attention": True,
        "reason": "failing" if failing else "stale",
        "days_since_item": days_since,
    }


def _download_status_column():
    return func.coalesce(LinkActivityEntity.download_status, LinkEntity.download_status)


def _filter_download_status(q, download_status: str):
    if download_status not in DOWNLOAD_STATUS_FILTERS:
        raise ValueError(f"Unsupported download_status: {download_status!r}")
    column = _download_status_column()
    if download_status == "done":
        return q.filter(column == "done")
    if download_status == "failed":
        return q.filter(column == "failed")
    if download_status == "pending":
        return q.filter(column.in_(("pending", "downloading")))
    return q.filter(or_(
        column.is_(None),
        column.notin_(("done", "failed", "pending", "downloading")),
    ))


def _needs_link_filters(query, link_ids, downloaded, download_status) -> bool:
    return bool(query) or link_ids is not None or downloaded is not None or download_status is not None


def _apply_activity_filters(
    session,
    q,
    user_id: int,
    *,
    activity_ids: Optional[List[str]] = None,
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
):
    if activity_ids is not None:
        q = q.filter(LinkActivityEntity.activity_id.in_(activity_ids))
    if tag is not None:
        tagged_activity_ids = session.query(EntityTagEntity.entity_id).filter(
            EntityTagEntity.user_id == user_id,
            EntityTagEntity.entity_type == "link",
            match_bidx(
                session, user_id, EntityTagEntity.tag, EntityTagEntity.tag_bidx, "tag", tag),
        )
        q = q.filter(LinkActivityEntity.activity_id.in_(tagged_activity_ids))
    if source_feed_id is not None:
        q = q.filter(LinkActivityEntity.source_feed_id == source_feed_id)
    if source is not None:
        if source == "sync":
            # Browser-sync records store source=NULL (not the literal 'sync'),
            # so '--source sync' must also match legacy NULL rows.
            q = q.filter(or_(
                LinkActivityEntity.source.is_(None),
                LinkActivityEntity.source == "sync",
            ))
        else:
            q = q.filter(LinkActivityEntity.source == source)
    q = apply_time_filter(q, LinkActivityEntity.timestamp, on=on, from_=from_, to=to, field_type="unix_ms", tz=tz)
    q = apply_time_filter(q, LinkActivityEntity.created_at_unix, on=created_on, from_=created_from, to=created_to, field_type="unix_ms", tz=tz)
    q = apply_time_filter(q, LinkActivityEntity.updated_at, on=updated_on, from_=updated_from, to=updated_to, tz=tz)
    return q


def _link_filter_query(
    session,
    user_id: int,
    *,
    query: Optional[str] = None,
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
):
    q = (
        session.query(LinkActivityEntity, LinkEntity)
        .join(LinkEntity, LinkActivityEntity.link_id == LinkEntity.id)
        .filter(LinkActivityEntity.user_id == user_id)
    )
    q = _apply_activity_filters(
        session, q, user_id,
        activity_ids=activity_ids, source_feed_id=source_feed_id, source=source,
        on=on, from_=from_, to=to,
        created_on=created_on, created_from=created_from, created_to=created_to,
        updated_on=updated_on, updated_from=updated_from, updated_to=updated_to,
        tag=tag, tz=tz,
    )
    if downloaded is True:
        q = q.filter(or_(
            LinkEntity.download_status == "done",
            LinkActivityEntity.download_status == "done",
        ))
    elif downloaded is False:
        q = q.filter(
            or_(LinkEntity.download_status != "done", LinkEntity.download_status.is_(None)),
            or_(LinkActivityEntity.download_status != "done", LinkActivityEntity.download_status.is_(None)),
        )
    if link_ids is not None:
        q = q.filter(LinkEntity.link_id.in_(link_ids))
    if download_status is not None:
        q = _filter_download_status(q, download_status)
    if query:
        q = _apply_link_text_query(session, q, user_id, query)
    return q


def _order_link_query(q, order: str, group_threads: bool):
    if group_threads:
        # Feed/source lists keep an X thread contiguous: rows sharing a
        # thread_id are ordered by post id inside the block, and blocks are
        # ordered by the thread's earliest visible post. Rows without thread
        # data are their own single-row thread.
        thread_key = func.coalesce(LinkEntity.thread_id, LinkEntity.link_id)
        row_time = func.coalesce(LinkEntity.published_at, LinkActivityEntity.timestamp)
        thread_anchor = func.min(row_time).over(partition_by=thread_key)
        return q.order_by(
            thread_anchor.desc(),
            thread_key,
            LinkEntity.post_order.asc().nullslast(),
            row_time.desc(),
            LinkActivityEntity.id.desc(),
        )
    # Only the plain library list honors `order`; a feed/source list keeps its
    # X-thread grouping (todo 4774 D6).
    if order == "asc":
        return q.order_by(LinkActivityEntity.timestamp.asc(), LinkActivityEntity.id.asc())
    return q.order_by(LinkActivityEntity.timestamp.desc(), LinkActivityEntity.id.desc())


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
    """Legacy offset/limit list (returns the bare array; no Python dedup)."""
    with get_db() as session:
        base = _link_filter_query(
            session, user_id,
            query=query, link_ids=link_ids, activity_ids=activity_ids,
            downloaded=downloaded, download_status=download_status,
            source_feed_id=source_feed_id, source=source,
            on=on, from_=from_, to=to,
            created_on=created_on, created_from=created_from, created_to=created_to,
            updated_on=updated_on, updated_from=updated_from, updated_to=updated_to,
            tag=tag, tz=tz,
        )
        q = _order_link_query(base, order, source_feed_id is not None or source is not None)
        rows = q.offset(offset).limit(limit).all()
        return [_row_to_dto(act, lnk) for act, lnk in rows]


def list_links_page(
    user_id: int,
    *,
    query: Optional[str] = None,
    page: int = 1,
    page_size: int = PAGE_SIZE_DEFAULT,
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
    """Paginated list; count and items share one filter definition and matched set."""
    _validate_page(page, page_size)
    with get_db() as session:
        needs_link = _needs_link_filters(query, link_ids, downloaded, download_status)
        if needs_link:
            base = _link_filter_query(
                session, user_id,
                query=query, link_ids=link_ids, activity_ids=activity_ids,
                downloaded=downloaded, download_status=download_status,
                source_feed_id=source_feed_id, source=source,
                on=on, from_=from_, to=to,
                created_on=created_on, created_from=created_from, created_to=created_to,
                updated_on=updated_on, updated_from=updated_from, updated_to=updated_to,
                tag=tag, tz=tz,
            )
            total = int(base.with_entities(func.count(LinkActivityEntity.id)).scalar() or 0)
            items_base = base
        else:
            count_q = (
                session.query(func.count())
                .select_from(LinkActivityEntity)
                .filter(LinkActivityEntity.user_id == user_id)
            )
            count_q = _apply_activity_filters(
                session, count_q, user_id,
                activity_ids=activity_ids, source_feed_id=source_feed_id, source=source,
                on=on, from_=from_, to=to,
                created_on=created_on, created_from=created_from, created_to=created_to,
                updated_on=updated_on, updated_from=updated_from, updated_to=updated_to,
                tag=tag, tz=tz,
            )
            total = int(count_q.scalar() or 0)
            items_base = None
        if (page - 1) * page_size >= total:
            return build_page_envelope(total, page, page_size, [])
        if items_base is None:
            items_base = _link_filter_query(
                session, user_id,
                query=query, link_ids=link_ids, activity_ids=activity_ids,
                downloaded=downloaded, download_status=download_status,
                source_feed_id=source_feed_id, source=source,
                on=on, from_=from_, to=to,
                created_on=created_on, created_from=created_from, created_to=created_to,
                updated_on=updated_on, updated_from=updated_from, updated_to=updated_to,
                tag=tag, tz=tz,
            )
        ordered = _order_link_query(items_base, order, source_feed_id is not None or source is not None)
        rows = ordered.offset((page - 1) * page_size).limit(page_size).all()
        items = [_row_to_dto(act, lnk) for act, lnk in rows]
        return build_page_envelope(total, page, page_size, items)


def _analytics_scope_filter(
    q,
    user_id: int,
    start_ms: Optional[int],
    end_ms: Optional[int],
    source_mode: Optional[str],
):
    q = q.filter(
        LinkActivityEntity.user_id == user_id,
        LinkActivityEntity.timestamp > 0,
    )
    if start_ms is not None:
        q = q.filter(
            LinkActivityEntity.timestamp >= start_ms,
            LinkActivityEntity.timestamp < end_ms,
        )
    if source_mode is not None:
        if source_mode == "browser":
            q = q.filter(or_(
                LinkActivityEntity.source.is_(None),
                LinkActivityEntity.source == "sync",
            ))
        else:
            q = q.filter(LinkActivityEntity.source == source_mode)
    return q


def _analytics_download_counts(
    user_id: int,
    start_ms: Optional[int],
    end_ms: Optional[int],
    source_kind: Optional[str],
    prev_start_ms: Optional[int],
    prev_end_ms: Optional[int],
):
    with get_db() as session:
        status_column = func.coalesce(LinkActivityEntity.download_status, LinkEntity.download_status)
        download_q = _analytics_scope_filter(
            session.query(status_column, func.count())
            .join(LinkEntity, LinkActivityEntity.link_id == LinkEntity.id),
            user_id, start_ms, end_ms, source_kind,
        )
        download = {"done": 0, "failed": 0, "pending": 0, "not_downloaded": 0}
        for status, count in download_q.group_by(status_column).all():
            download[normalize_download_status(status)] += int(count)
        links_added_prev = None
        if prev_start_ms is not None:
            prev_q = _analytics_scope_filter(
                session.query(func.count()),
                user_id, prev_start_ms, prev_end_ms, source_kind,
            )
            links_added_prev = int(prev_q.scalar() or 0)
        return download, links_added_prev


def _analytics_trend_and_feeds(
    user_id: int,
    resolved: dict,
    tz_name: str,
    source_kind: Optional[str],
):
    start_ms = resolved["start_ms"]
    end_ms = resolved["end_ms"]
    with get_db() as session:
        if resolved["granularity"] is not None:
            granularity = resolved["granularity"]
            start_date = date.fromisoformat(resolved["from"])
            end_date = date.fromisoformat(resolved["to"])
        else:
            granularity = "day"
            start_date = end_date = None
        offset_ms = fixed_tz_offset_ms(tz_name)
        if offset_ms is not None:
            day_expr = func.floor(
                (cast(LinkActivityEntity.timestamp, Float) + offset_ms) / float(DAY_MS)
            )
        else:
            day_expr = func.date(func.timezone(
                tz_name,
                func.to_timestamp(cast(LinkActivityEntity.timestamp, Float) / 1000.0),
            ))
        trend_q = _analytics_scope_filter(
            session.query(
                day_expr,
                LinkActivityEntity.source,
                func.count(),
            ),
            user_id, start_ms, end_ms, source_kind,
        )
        day_rows = trend_q.group_by(
            day_expr,
            LinkActivityEntity.source,
        ).all()
        raw_trend = []
        for day_value, raw_source, count in day_rows:
            if day_value is None:
                continue
            if offset_ms is not None:
                bucket_day = date(1970, 1, 1) + timedelta(days=int(day_value))
            else:
                bucket_day = day_value
            raw_trend.append((bucket_day, raw_source, int(count)))
        if resolved["granularity"] is None:
            days = [row[0] for row in raw_trend]
            if days:
                start_date = min(days)
                end_date = max(days)
                span_days = (end_date - start_date).days + 1
                granularity = "day" if span_days <= 92 else "week"

        feeds = session.query(RssFeedEntity).filter_by(user_id=user_id).all()
        feed_count_q = _analytics_scope_filter(
            session.query(LinkActivityEntity.source_feed_id, func.count()),
            user_id, start_ms, end_ms, None,
        ).filter(LinkActivityEntity.source_feed_id.isnot(None)).group_by(
            LinkActivityEntity.source_feed_id,
        )
        feed_counts = [(feed_id, int(count)) for feed_id, count in feed_count_q.all() if count]
        return raw_trend, granularity, start_date, end_date, feeds, feed_counts


def _analytics_time_distribution(
    user_id: int,
    start_ms: Optional[int],
    end_ms: Optional[int],
    td_basis: str,
    tz_name: str,
) -> dict:
    with get_db() as session:
        td_q = _analytics_scope_filter(
            session.query(func.count()).select_from(LinkActivityEntity),
            user_id, start_ms, end_ms, td_basis,
        )
        weekday = [0] * 7
        hour = [0] * 24
        offset_ms = fixed_tz_offset_ms(tz_name)
        if offset_ms is not None:
            local_hour_expr = func.floor(
                (cast(LinkActivityEntity.timestamp, Float) + offset_ms) / 3600000.0
            )
            hour_rows = td_q.with_entities(local_hour_expr, func.count()).group_by(local_hour_expr).all()
            for local_hour, count in hour_rows:
                local_hour = int(local_hour)
                weekday[(local_hour // 24 + 4) % 7] += int(count)
                hour[local_hour % 24] += int(count)
        else:
            local_timestamp = func.timezone(
                tz_name,
                func.to_timestamp(cast(LinkActivityEntity.timestamp, Float) / 1000.0),
            )
            dow_expr = func.extract("dow", local_timestamp)
            hour_expr = func.extract("hour", local_timestamp)
            hour_rows = td_q.with_entities(dow_expr, hour_expr, func.count()).group_by(
                dow_expr, hour_expr,
            ).all()
            for dow, hr, count in hour_rows:
                weekday[int(dow)] += int(count)
                hour[int(hr)] += int(count)
        return {"basis": td_basis, "weekday": weekday, "hour": hour}


def get_link_analytics(
    user_id: int,
    from_: Optional[str] = None,
    to: Optional[str] = None,
    tz: Optional[str] = None,
    source: Optional[str] = None,
) -> dict:
    """Aggregate the link dashboard payload for one owner.

    Every card scopes by the activity content time (`link_activity.timestamp`),
    skipping non-positive invalid timestamps so trend, download, feed and KPI
    totals share one predicate. The independent activity aggregates (download
    status, trend, time distribution, feed counts) run in parallel on their own
    sessions so a cold covering-index scan does not serialize every card.
    """
    tz_name = resolve_tz_name(tz)
    resolved = resolve_analytics_range(from_, to, tz_name)
    source_kind = normalize_source_filter(source)
    now_ms = int(time.time() * 1000)
    start_ms = resolved["start_ms"]
    end_ms = resolved["end_ms"]
    td_basis = source_kind or "browser"

    with ThreadPoolExecutor(max_workers=3) as pool:
        download_future = pool.submit(
            _analytics_download_counts,
            user_id, start_ms, end_ms, source_kind,
            resolved["prev_start_ms"], resolved["prev_end_ms"],
        )
        trend_feed_future = pool.submit(
            _analytics_trend_and_feeds,
            user_id, resolved, tz_name, source_kind,
        )
        time_future = pool.submit(
            _analytics_time_distribution,
            user_id, start_ms, end_ms, td_basis, tz_name,
        )
        download, links_added_prev = download_future.result()
        raw_trend, granularity, start_date, end_date, feeds, feed_counts = trend_feed_future.result()
        time_distribution = time_future.result()

    links_added = sum(download.values())

    if start_date is None:
        trend = []
    else:
        buckets = bucket_dates(start_date, end_date, granularity)
        bucketed: dict = {}
        for bucket_day, raw_source, count in raw_trend:
            bucket_date = (
                bucket_day - timedelta(days=bucket_day.weekday())
                if granularity == "week" else bucket_day
            )
            key = (bucket_date.isoformat(), raw_source)
            bucketed[key] = bucketed.get(key, 0) + count
        trend = build_trend(
            [(bucket, raw_source, count) for (bucket, raw_source), count in bucketed.items()],
            buckets,
        )

    feed_by_id = {feed.rss_feed_id: feed for feed in feeds}
    live_feed_ids = {feed.rss_feed_id for feed in feeds if feed.deleted_at is None}
    feed_counts.sort(key=lambda row: (-row[1], row[0]))
    active_feeds = sum(1 for feed_id, _count in feed_counts if feed_id in live_feed_ids)
    feed_ranking = []
    for feed_id, count in feed_counts[:8]:
        feed = feed_by_id.get(feed_id)
        feed_ranking.append({
            "feed_id": feed_id,
            "title": feed.title if feed else None,
            "url": feed.url if feed else None,
            "count": count,
            "last_item_ts": feed.last_item_ts if feed else None,
            "last_fetched_at": feed.last_fetched_at if feed else None,
            "fetch_failure_count": int(feed.fetch_failure_count or 0) if feed else 0,
            "deleted": bool(feed.deleted_at) if feed else False,
        })
    feeds_attention = []
    for feed in feeds:
        if feed.deleted_at is not None:
            continue
        state = feed_attention_state(feed, now_ms)
        if not state["needs_attention"]:
            continue
        feeds_attention.append({
            "feed_id": feed.rss_feed_id,
            "title": feed.title,
            "reason": state["reason"],
            "days_since_item": state["days_since_item"],
            "fetch_failure_count": int(feed.fetch_failure_count or 0),
        })
    feeds_attention.sort(key=lambda item: (
        item["reason"] != "failing",
        -(item["days_since_item"] or 0),
        item["feed_id"],
    ))

    return {
        "range": {
            "from": resolved["from"],
            "to": resolved["to"],
            "tz": tz_name,
        },
        "granularity": granularity,
        "kpis": {
            "links_added": links_added,
            "links_added_prev": links_added_prev,
            "download": download,
            "feeds": {
                "total": len(live_feed_ids),
                "active": active_feeds,
                "attention": len(feeds_attention),
            },
        },
        "trend": trend,
        "feed_ranking": feed_ranking,
        "feeds_attention": feeds_attention,
        "time_distribution": time_distribution,
    }


def list_link_summaries(
    user_id: int,
    query: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    on: Optional[str] = None,
    from_: Optional[str] = None,
    to: Optional[str] = None,
) -> List[LinkSummary]:
    with get_db() as session:
        q = (
            session.query(LinkActivityEntity, LinkEntity)
            .join(LinkEntity, LinkActivityEntity.link_id == LinkEntity.id)
            .filter(LinkActivityEntity.user_id == user_id)
        )
        q = apply_time_filter(q, LinkActivityEntity.timestamp, on=on, from_=from_, to=to, field_type="unix_ms")
        if query:
            q = _apply_link_text_query(session, q, user_id, query)
        q = q.order_by(LinkActivityEntity.timestamp.desc())
        q = q.offset(offset).limit(limit)

        # Group by link, preserving order of first appearance
        grouped: OrderedDict[int, LinkSummary] = OrderedDict()
        for act, lnk in q.all():
            if lnk.id not in grouped:
                grouped[lnk.id] = LinkSummary(
                    link_id=lnk.link_id,
                    base_url=lnk.base_url,
                    title=lnk.title,
                    timestamps=[act.timestamp],
                    download_status=lnk.download_status,
                    content_key=lnk.content_key,
                    summary_content_key=lnk.summary_content_key,
                )
            else:
                grouped[lnk.id].timestamps.append(act.timestamp)
        return list(grouped.values())


def get_link(user_id: int, activity_id: str) -> Optional[LinkActivity]:
    with get_db() as session:
        row = (
            session.query(LinkActivityEntity, LinkEntity)
            .join(LinkEntity, LinkActivityEntity.link_id == LinkEntity.id)
            .filter(LinkActivityEntity.user_id == user_id, LinkActivityEntity.activity_id == activity_id)
            .first()
        )
        if not row:
            return None
        return _row_to_dto(row[0], row[1])


def get_links_by_activity_ids(user_id: int, activity_ids: List[str]) -> List[LinkActivity]:
    """Owner-scoped IN lookup for tag hydration (activity_id is the public carrier id)."""
    if not activity_ids:
        return []
    with get_db() as session:
        rows = (
            session.query(LinkActivityEntity, LinkEntity)
            .join(LinkEntity, LinkActivityEntity.link_id == LinkEntity.id)
            .filter(
                LinkActivityEntity.user_id == user_id,
                LinkActivityEntity.activity_id.in_(activity_ids),
            )
            .all()
        )
        return [_row_to_dto(activity, link) for activity, link in rows]


_YOUTUBE_HOSTS = ("youtube.com", "youtu.be")


def _is_youtube_host(host: str) -> bool:
    host = (host or "").lower()
    return any(host == suffix or host.endswith("." + suffix) for suffix in _YOUTUBE_HOSTS)


def extract_youtube_video_id(url: str) -> Optional[str]:
    """Extract the video ID from any YouTube URL form, else None."""
    try:
        parsed = urlsplit(url or "")
    except ValueError:
        return None
    if not _is_youtube_host(parsed.hostname or ""):
        return None
    if (parsed.hostname or "").lower().endswith("youtu.be"):
        video_id = parsed.path.lstrip("/").split("/")[0].strip()
        return video_id or None
    path = parsed.path or ""
    if path == "/watch":
        values = parse_qs(parsed.query).get("v")
        if values and values[0].strip():
            return values[0].strip()
        return None
    match = re.match(r"^/(?:embed|v|shorts|live)/([^/?]+)", path)
    if match:
        return match.group(1).strip() or None
    return None


def find_youtube_link(user_id: int, video_id: str) -> Optional[dict]:
    """Find this owner's existing link/content for a YouTube video ID.

    Matches both ID-preserving base URLs (youtu.be/embed/live/shorts) and
    activity URLs under a query-stripped `/watch` base URL, across legacy
    shared rows and the owner's sealed rows. Prefers a match with content.
    """
    video_id = (video_id or "").strip()
    if not video_id:
        return None
    with get_db() as session:
        from storage.crypto.query import active
        if active(session, user_id):
            own = session.query(LinkEntity).filter(LinkEntity.user_id == user_id).all()
            legacy = session.query(LinkEntity).filter(
                LinkEntity.user_id.is_(None),
                or_(
                    LinkEntity.base_url.like("%youtube%"),
                    LinkEntity.base_url.like("%youtu.be%"),
                ),
            ).all()
            links = legacy + own
        else:
            links = session.query(LinkEntity).filter(
                or_(LinkEntity.user_id == user_id, LinkEntity.user_id.is_(None)),
                or_(
                    LinkEntity.base_url.like("%youtube%"),
                    LinkEntity.base_url.like("%youtu.be%"),
                ),
            ).all()

        matches: list[tuple[bool, int, dict]] = []
        for link in links:
            host = (urlsplit(link.base_url or "").hostname or "").lower()
            if not _is_youtube_host(host):
                continue
            base_video_id = extract_youtube_video_id(link.base_url)
            if base_video_id == video_id:
                activity = (
                    session.query(LinkActivityEntity)
                    .filter(
                        LinkActivityEntity.user_id == user_id,
                        LinkActivityEntity.link_id == link.id,
                    )
                    .order_by(LinkActivityEntity.timestamp.desc(), LinkActivityEntity.id.desc())
                    .first()
                )
                content_activity = None
                if not link.content_key:
                    content_activity = (
                        session.query(LinkActivityEntity)
                        .filter(
                            LinkActivityEntity.user_id == user_id,
                            LinkActivityEntity.link_id == link.id,
                            LinkActivityEntity.content_key.isnot(None),
                        )
                        .order_by(LinkActivityEntity.timestamp.desc(), LinkActivityEntity.id.desc())
                        .first()
                    )
                content_key = link.content_key or (
                    content_activity.content_key if content_activity else None
                )
                activity_id = (
                    content_activity.activity_id
                    if content_activity
                    else None
                )
                title = link.title or (activity.title if activity else None)
                matches.append((
                    bool(content_key),
                    link.id,
                    {
                        "found": True,
                        "link_id": link.link_id,
                        "activity_id": activity_id,
                        "url": (
                            (activity.url if activity else link.base_url)
                            if activity_id else link.base_url
                        ),
                        "base_url": link.base_url,
                        "title": title,
                        "download_status": link.download_status,
                        "content_key": content_key,
                        "summary_content_key": (
                            content_activity.summary_content_key
                            if content_activity and content_activity.summary_content_key
                            else link.summary_content_key
                        ),
                    },
                ))
                continue

            if base_video_id is not None:
                continue
            # A query-stripped `/watch` (or similar) base URL keeps the video ID
            # only in each activity URL; match per activity.
            activities = (
                session.query(LinkActivityEntity)
                .filter(
                    LinkActivityEntity.user_id == user_id,
                    LinkActivityEntity.link_id == link.id,
                )
                .order_by(LinkActivityEntity.timestamp.desc(), LinkActivityEntity.id.desc())
                .all()
            )
            matching = [
                act for act in activities
                if extract_youtube_video_id(act.url) == video_id
            ]
            if not matching:
                continue
            with_content = [act for act in matching if act.content_key]
            chosen = with_content[0] if with_content else matching[0]
            matches.append((
                bool(chosen.content_key),
                link.id,
                {
                    "found": True,
                    "link_id": link.link_id,
                    "activity_id": chosen.activity_id,
                    "url": chosen.url,
                    "base_url": link.base_url,
                    "title": chosen.title or link.title,
                    "download_status": chosen.download_status or link.download_status,
                    "content_key": chosen.content_key,
                    "summary_content_key": (
                        chosen.summary_content_key or link.summary_content_key
                    ),
                },
            ))

        if not matches:
            return None
        matches.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return matches[0][2]


def _strip_query(url: str) -> str:
    """Return URL without query string and fragment."""
    idx = url.find('?')
    if idx != -1:
        return url[:idx]
    idx = url.find('#')
    if idx != -1:
        return url[:idx]
    return url


def strip_query(url: str) -> str:
    """Public alias of `_strip_query` for feed-entry URL matching."""
    return _strip_query(url)


def _text_matches(value: Optional[str], needle: str) -> bool:
    return needle in (value or "")


def _apply_link_text_query(session, query, user_id: int, needle: str):
    """Legacy rows keep SQL LIKE. Encrypted rows are matched after they are opened."""
    from storage.crypto.query import active
    pattern = f"%{needle}%"
    legacy = and_(
        LinkEntity.user_id.is_(None),
        or_(LinkEntity.title.like(pattern), LinkEntity.base_url.like(pattern)),
    )
    if not active(session, user_id):
        return query.filter(
            or_(LinkEntity.user_id == user_id, LinkEntity.user_id.is_(None)),
            or_(LinkEntity.title.like(pattern), LinkEntity.base_url.like(pattern)),
        )
    owned = session.query(LinkEntity).filter(LinkEntity.user_id == user_id).all()
    matched = [row.id for row in owned if _text_matches(row.title, needle) or _text_matches(row.base_url, needle)]
    return query.filter(or_(LinkEntity.id.in_(matched or [-1]), legacy))


def may_reuse_link(owner_id: Optional[int], caller_id: int) -> bool:
    """Legacy rows have no owner. A per-user row belongs only to that owner."""
    return owner_id is None or owner_id == caller_id


def sealed_link_visible(owner_id: Optional[int], caller_id: int) -> bool:
    return owner_id == caller_id


def _host_slug_matches(base_url: str, netloc: str, slug: str) -> bool:
    parsed = urlsplit(base_url or "")
    path = parsed.path.rstrip("/")
    found = path.rsplit("/", 1)[-1] if path else ""
    return parsed.netloc.lower() == netloc.lower() and found == slug


def _upsert_link(
    session,
    url: str,
    title: Optional[str],
    published_at: Optional[int] = None,
    user_id: Optional[int] = None,
    thread_id: Optional[str] = None,
    post_order: Optional[int] = None,
) -> LinkEntity:
    """Upsert a link by base_url. Encrypted tenants get their own row; legacy rows stay global."""
    from storage.crypto.query import active, match_bidx
    base_url = _strip_query(url)
    encrypted = user_id is not None and active(session, user_id)
    if encrypted:
        entity = session.query(LinkEntity).filter(
            LinkEntity.user_id == user_id,
            match_bidx(session, user_id, LinkEntity.base_url, LinkEntity.base_url_bidx, "base_url", base_url),
        ).first()
    else:
        entity = session.query(LinkEntity).filter_by(base_url=base_url, user_id=None).first()
    if entity:
        if title is not None:
            entity.title = title
        if published_at is not None and entity.published_at is None:
            entity.published_at = published_at
        # Thread metadata only comes from the X ingest path; it may arrive after
        # the row's first sight (backfill), so an explicit value overwrites.
        if thread_id is not None:
            entity.thread_id = thread_id
        if post_order is not None:
            entity.post_order = post_order
    else:
        link_id = generate_id()
        while session.query(LinkEntity).filter_by(link_id=link_id).first():
            link_id = generate_id()
        entity = LinkEntity(
            link_id=link_id,
            user_id=user_id if encrypted else None,
            base_url=base_url,
            title=title,
            published_at=published_at,
            thread_id=thread_id,
            post_order=post_order,
        )
        session.add(entity)
        session.flush()
    return entity


def create_link_entity_for_migration(
    session,
    url: str,
    title: Optional[str],
    timestamp: int,
    content_key: str,
) -> LinkEntity:
    """Create a migrated link row without creating user activity history."""
    base_url = _strip_query(url)
    existing = session.query(LinkEntity).filter_by(base_url=base_url).first()
    if existing:
        return existing
    link_id = generate_id()
    while session.query(LinkEntity).filter_by(link_id=link_id).first():
        link_id = generate_id()
    entity = LinkEntity(
        link_id=link_id,
        base_url=base_url,
        title=title,
        download_status="done",
        content_key=content_key,
        source=None,
    )
    entity.created_at_unix = timestamp
    entity.updated_at_unix = timestamp
    session.add(entity)
    session.flush()
    return entity


def _existing_visits_in_window(
    session,
    user_id: int,
    link_id: int,
    timestamp: int,
    window_ms: int = REPEAT_WINDOW_MS,
) -> List[LinkActivityEntity]:
    return (
        session.query(LinkActivityEntity)
        .filter(
            LinkActivityEntity.user_id == user_id,
            LinkActivityEntity.link_id == link_id,
            LinkActivityEntity.timestamp > timestamp - window_ms,
            LinkActivityEntity.timestamp < timestamp + window_ms,
        )
        .order_by(LinkActivityEntity.timestamp.asc(), LinkActivityEntity.id.asc())
        .all()
    )


def _skip_repeat_visit(user_id: int, link_id: int, timestamp: int, existing_rows) -> bool:
    """True when this visit falls inside an existing five-minute link burst."""
    if not existing_rows:
        return False
    visit = {"user_id": user_id, "link_id": link_id, "timestamp": timestamp}
    existing = {visit_key(user_id, link_id): [row.timestamp for row in existing_rows]}
    return not select_new_visits([visit], existing)


def save_link(
    user_id: int,
    url: str,
    title: Optional[str],
    timestamp: int,
    published_at: Optional[int] = None,
) -> LinkActivity:
    """Record a link visit, skipping repeats of the same link within five minutes.

    The earliest visit of a burst is kept; a skipped visit returns the kept row.
    """
    with get_db() as session:
        link = _upsert_link(session, url, title, published_at=published_at, user_id=user_id)
        existing_rows = _existing_visits_in_window(session, user_id, link.id, timestamp)
        if _skip_repeat_visit(user_id, link.id, timestamp, existing_rows):
            return _row_to_dto(existing_rows[0], link)
        activity = LinkActivityEntity(
            user_id=user_id,
            activity_id=generate_long_id(),
            link_id=link.id,
            url=url,
            title=title,
            timestamp=timestamp,
        )
        session.add(activity)
        session.flush()
        return _row_to_dto(activity, link)


def find_rss_links_by_host_slug(base_url: str, user_id: Optional[int] = None) -> List[LinkEntity]:
    """Find RSS alias candidates for this owner, plus legacy shared rows."""
    parsed = urlsplit(base_url)
    path = parsed.path.rstrip('/')
    slug = path.rsplit('/', 1)[-1]
    if parsed.scheme not in ('http', 'https') or not parsed.netloc or not slug:
        return []
    with get_db() as session:
        stripped = _strip_query(base_url)
        legacy = session.query(LinkEntity).filter(
            LinkEntity.user_id.is_(None),
            or_(
                LinkEntity.base_url == stripped,
                and_(
                    LinkEntity.source == "rss",
                    func.lower(func.split_part(LinkEntity.base_url, "/", 3)) == parsed.netloc.lower(),
                    func.regexp_replace(LinkEntity.base_url, r"^.*/([^/]+)/?$", r"\1") == slug,
                ),
            ),
        ).order_by(LinkEntity.created_at, LinkEntity.id).all()
        sealed = []
        if user_id is not None:
            sealed = session.query(LinkEntity).filter(
                LinkEntity.user_id == user_id,
            ).all()
        extra = [
            row for row in sealed
            if sealed_link_visible(row.user_id, user_id) and (
                row.base_url == stripped or (row.source == "rss" and _host_slug_matches(row.base_url, parsed.netloc, slug))
            )
        ]
        seen = {row.id for row in legacy}
        return legacy + [row for row in extra if row.id not in seen]


def _rewrite_rss_activity_urls(session, link_id: int, user_id: int, url: str) -> None:
    """Assign per owned row so the flush hook applies its key/version policy."""
    for activity in session.query(LinkActivityEntity).filter_by(
        link_id=link_id, source="rss", user_id=user_id,
    ).all():
        activity.url = url


def save_link_rss(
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

    Upserts LinkEntity (title/published_at, and source on first sight). Reuses an
    activity only when it is already source='rss', regardless of source_feed_id.
    A blank-source visit is left unchanged and a new RSS activity is inserted
    beside it when it is outside the five-minute repeat window. Another feed's
    RSS row for the same link is reused and keeps its source_feed_id. Alias URL rewrite updates this owner's rss activities on the
    link. `thread_id` / `post_order` are written when provided (X ingest and its
    backfill), overwriting older NULL or stale values. The bool indicates whether
    a new activity row was created; a same-link visit within five minutes is
    skipped and returns the kept row with False.
    """
    with get_db() as session:
        link = None
        if reuse_link_id is not None:
            link = session.query(LinkEntity).filter_by(
                link_id=reuse_link_id, source='rss',
            ).with_for_update().first()
            if link is not None and not may_reuse_link(link.user_id, user_id):
                link = None
        if link is not None:
            link.base_url = _strip_query(url)
            if title is not None:
                link.title = title
            if published_at is not None and link.published_at is None:
                link.published_at = published_at
            if thread_id is not None:
                link.thread_id = thread_id
            if post_order is not None:
                link.post_order = post_order
            _rewrite_rss_activity_urls(session, link.id, user_id, url)
        else:
            link = _upsert_link(
                session, url, title, published_at=published_at, user_id=user_id,
                thread_id=thread_id, post_order=post_order,
            )
        if link.source is None:
            link.source = "rss"
            link.source_feed_id = source_feed_id
        existing = session.query(LinkActivityEntity).filter_by(
            user_id=user_id, link_id=link.id, source='rss',
        ).first()
        if existing:
            session.flush()
            return _row_to_dto(existing, link), False
        existing_rows = _existing_visits_in_window(session, user_id, link.id, timestamp)
        if _skip_repeat_visit(user_id, link.id, timestamp, existing_rows):
            session.flush()
            return _row_to_dto(existing_rows[0], link), False
        activity = LinkActivityEntity(
            user_id=user_id,
            activity_id=generate_long_id(),
            link_id=link.id,
            url=url,
            title=title,
            timestamp=timestamp,
            source="rss",
            source_feed_id=source_feed_id,
        )
        session.add(activity)
        session.flush()
        return _row_to_dto(activity, link), True


def save_link_fetch(
    user_id: int,
    url: str,
    title: Optional[str],
    timestamp: int,
) -> LinkActivity:
    """Record an interactive `y link fetch` visit.

    Upserts the LinkEntity then appends a LinkActivityEntity with
    `source='fetch'` (activity-level only: link-level `source` drives RSS
    auto-download and is deliberately left untouched). A repeat of the same link
    within five minutes is skipped and the kept row returned.
    """
    with get_db() as session:
        link = _upsert_link(session, url, title, published_at=None, user_id=user_id)
        existing_rows = _existing_visits_in_window(session, user_id, link.id, timestamp)
        if _skip_repeat_visit(user_id, link.id, timestamp, existing_rows):
            return _row_to_dto(existing_rows[0], link)
        activity = LinkActivityEntity(
            user_id=user_id,
            activity_id=generate_long_id(),
            link_id=link.id,
            url=url,
            title=title,
            timestamp=timestamp,
            source="fetch",
        )
        session.add(activity)
        session.flush()
        return _row_to_dto(activity, link)


def _batch_generate_long_ids(n: int, existing: Optional[Set[str]] = None) -> List[str]:
    """Pre-generate n unique long IDs, avoiding collisions with existing set."""
    ids: List[str] = []
    seen = set(existing or ())
    while len(ids) < n:
        new_id = generate_long_id()
        if new_id not in seen:
            seen.add(new_id)
            ids.append(new_id)
    return ids


_MINT_ROUNDS = 8


def _mint_free_link_ids(n: int, taken_among: Callable[[List[str]], Set[str]]) -> List[str]:
    """Mint `n` 6-hex ids that `taken_among(pool)` reports as free.

    One round draws a superset pool (`n` plus slack) and screens the whole pool
    in one call, so every returned id is known free against the full stored set
    rather than just against the collisions of a first sample (todo 4630,
    review round 1). Extra rounds only run if the pool comes up short, which at
    281k of 16.7M stored ids (~98.3% free) does not happen in practice.
    """
    if n <= 0:
        return []
    free: List[str] = []
    reserved: Set[str] = set()
    for round_index in range(_MINT_ROUNDS):
        if round_index:
            logger.debug(
                "_mint_free_link_ids: extra pool round {} for n={}", round_index, n
            )
        want = n - len(free)
        pool = mint_link_ids(want + max(32, want), reserved)
        stored = taken_among(pool)
        free.extend(candidate for candidate in pool if candidate not in stored)
        reserved.update(pool)
        if len(free) >= n:
            return free[:n]
    raise RuntimeError(
        f"Failed to mint {n} free link ids after {_MINT_ROUNDS} pool rounds"
    )


def save_links_batch(user_id: int, links: List[dict]) -> int:
    """Batch upsert links and insert activities. Returns count of activities created.

    Same-link visits within five minutes are skipped, keeping the earliest visit
    per burst (input order is ignored; each link is sorted by timestamp). New
    `link_id`s are minted against the ids already stored, so a batch no longer
    dies on `link_link_id_key`. A unique violation that still slips through (for
    example a concurrent writer) retries the whole batch once with fresh ids;
    the batch is atomic either way (todo 4630).
    """
    if not links:
        return 0

    try:
        return _save_links_batch_once(user_id, links)
    except IntegrityError:
        logger.warning(
            "save_links_batch: unique violation, retrying once with fresh ids "
            "(user_id={}, links={})",
            user_id,
            len(links),
        )
        return _save_links_batch_once(user_id, links)


def _save_links_batch_once(user_id: int, links: List[dict]) -> int:
    with get_db() as session:
        # 1. Collect all base_urls and timestamps
        base_url_map: dict[str, dict] = {}  # base_url -> latest item (for title update)
        for item in links:
            base_url = _strip_query(item['url'])
            # Keep latest title per base_url
            existing = base_url_map.get(base_url)
            if existing is None or item['timestamp'] > existing['timestamp']:
                base_url_map[base_url] = item
            item['_base_url'] = base_url

        timestamps = [item['timestamp'] for item in links]

        from storage.crypto.query import active
        link_by_base_url: dict[str, LinkEntity] = {}
        if active(session, user_id):
            for base_url, item in base_url_map.items():
                link_by_base_url[base_url] = _upsert_link(
                    session, item["url"], item.get("title"),
                    published_at=item.get("published_at"), user_id=user_id,
                )
        else:
            existing_links = session.query(LinkEntity).filter(
                LinkEntity.base_url.in_(list(base_url_map.keys())),
                or_(LinkEntity.user_id == user_id, LinkEntity.user_id.is_(None)),
            ).all()
            link_by_base_url = {link.base_url: link for link in existing_links}

        # 3. Batch load existing activities by user+timestamp for dedup
        existing_activities = session.query(LinkActivityEntity.timestamp).filter(
            LinkActivityEntity.user_id == user_id,
            LinkActivityEntity.timestamp.in_(timestamps),
        ).all()
        existing_ts: Set[int] = {row.timestamp for row in existing_activities}

        # 4. Upsert links (only new ones need insert, existing get title updated)
        new_base_urls = [base_url for base_url in base_url_map if base_url not in link_by_base_url]
        new_link_ids: dict[str, str] = {}
        if new_base_urls:
            # Pre-check the whole minted pool in one query, so the ids kept are
            # free against every stored row (not just a first sample).
            minted = _mint_free_link_ids(
                len(new_base_urls),
                lambda pool: {
                    row.link_id
                    for row in session.query(LinkEntity.link_id).filter(
                        LinkEntity.link_id.in_(pool)
                    )
                },
            )
            new_link_ids = dict(zip(new_base_urls, minted, strict=True))

        for base_url, item in base_url_map.items():
            entity = link_by_base_url.get(base_url)
            published_at = item.get('published_at')
            if entity:
                title = item.get('title')
                if title is not None:
                    entity.title = title
                if published_at is not None and entity.published_at is None:
                    entity.published_at = published_at
            else:
                entity = LinkEntity(
                    link_id=new_link_ids[base_url],
                    user_id=user_id if active(session, user_id) else None,
                    base_url=base_url,
                    title=item.get('title'),
                    published_at=published_at,
                )
                session.add(entity)
                link_by_base_url[base_url] = entity
        session.flush()  # get IDs for new links

        # 5. Bulk insert new activities (dedup by timestamp + five-minute link burst)
        count = 0
        seen_ts: Set[int] = set()
        new_items: List[dict] = []
        for item in links:
            if item['timestamp'] not in existing_ts and item['timestamp'] not in seen_ts:
                seen_ts.add(item['timestamp'])
                new_items.append(item)
        if not new_items:
            return 0
        link_internal_ids = [entity.id for entity in link_by_base_url.values() if entity.id is not None]
        existing_window: dict = {}
        if link_internal_ids:
            min_ts = min(item['timestamp'] for item in new_items)
            max_ts = max(item['timestamp'] for item in new_items)
            rows = session.query(
                LinkActivityEntity.link_id,
                LinkActivityEntity.timestamp,
            ).filter(
                LinkActivityEntity.user_id == user_id,
                LinkActivityEntity.link_id.in_(link_internal_ids),
                LinkActivityEntity.timestamp >= min_ts - REPEAT_WINDOW_MS,
                LinkActivityEntity.timestamp <= max_ts + REPEAT_WINDOW_MS,
            ).all()
            for row_link_id, row_ts in rows:
                key = visit_key(user_id, row_link_id)
                existing_window.setdefault(key, []).append(row_ts)
        visits = []
        for item in new_items:
            link_entity = link_by_base_url[item['_base_url']]
            visits.append({
                "user_id": user_id,
                "link_id": link_entity.id,
                "timestamp": item['timestamp'],
                "_item": item,
            })
        selected = select_new_visits(visits, existing_window)
        activity_ids = _batch_generate_long_ids(len(selected))
        for i, visit in enumerate(selected):
            item = visit["_item"]
            link_entity = link_by_base_url[item['_base_url']]
            activity = LinkActivityEntity(
                user_id=user_id,
                activity_id=activity_ids[i],
                link_id=link_entity.id,
                url=item['url'],
                title=item.get('title'),
                timestamp=item['timestamp'],
            )
            session.add(activity)
            count += 1

    return count


def delete_link(user_id: int, activity_id: str) -> bool:
    with get_db() as session:
        entity = session.query(LinkActivityEntity).filter_by(
            user_id=user_id, activity_id=activity_id
        ).first()
        if not entity:
            return False
        session.delete(entity)
        return True


def get_links_by_ids(link_ids: List[str], user_id: Optional[int] = None) -> List[LinkEntity]:
    """Fetch LinkEntity rows by link_id list (owner-scoped when user_id is given)."""
    if not link_ids:
        return []
    with get_db() as session:
        q = session.query(LinkEntity).filter(LinkEntity.link_id.in_(link_ids))
        if user_id is not None:
            q = q.filter(or_(LinkEntity.user_id == user_id, LinkEntity.user_id.is_(None)))
        return q.all()


def get_links_with_latest_activity(user_id: int, link_ids: List[str]) -> List[dict]:
    """Fetch links with their latest activity_id for a given user."""
    if not link_ids:
        return []
    from sqlalchemy import func
    with get_db() as session:
        links = session.query(LinkEntity).filter(LinkEntity.link_id.in_(link_ids)).all()
        link_id_to_entity = {link.link_id: link for link in links}
        # Get latest activity_id per link (by internal id)
        link_internal_ids = [link.id for link in links]
        activity_rows = (
            session.query(
                LinkActivityEntity.link_id,
                func.max(LinkActivityEntity.activity_id).label("activity_id"),
            )
            .filter(
                LinkActivityEntity.user_id == user_id,
                LinkActivityEntity.link_id.in_(link_internal_ids),
            )
            .group_by(LinkActivityEntity.link_id)
            .all()
        )
        internal_to_activity = {r.link_id: r.activity_id for r in activity_rows}
        result = []
        for link_id_str in link_ids:
            entity = link_id_to_entity.get(link_id_str)
            if not entity:
                continue
            result.append({
                "link_id": entity.link_id,
                "base_url": entity.base_url,
                "title": entity.title,
                "download_status": entity.download_status,
                "content_key": entity.content_key,
                "summary_content_key": entity.summary_content_key,
                "activity_id": internal_to_activity.get(entity.id),
            })
        return result


def get_links_by_urls(urls: List[str], user_id: int) -> List[LinkEntity]:
    """Fetch this owner's links plus legacy shared rows for these base URLs."""
    if not urls:
        return []
    base_urls = {_strip_query(u) for u in urls}
    with get_db() as session:
        legacy = session.query(LinkEntity).filter(
            LinkEntity.user_id.is_(None), LinkEntity.base_url.in_(base_urls),
        ).all()
        sealed = session.query(LinkEntity).filter(
            LinkEntity.user_id == user_id,
        ).all()
        return legacy + [
            row for row in sealed
            if sealed_link_visible(row.user_id, user_id) and row.base_url in base_urls
        ]


def resolve_url(user_id: int, url: str) -> dict:
    """Resolve a URL against the link library.

    Strips fragment/query to derive base_url and looks up LinkEntity, then an
    exact-URL activity for this user. Falls back to that link's latest activity
    only when the input has no query (`fragless == base_url`). A query URL with
    no exact activity keeps `activity_id` None and the link's own status/keys.

    Returns a dict with `base_url` and `found`. When found, also fills
    `link_id`, `activity_id` (may be None), `download_status`, and `content_key`.
    """
    fragless = url.split('#', 1)[0]
    base_url = _strip_query(url)
    with get_db() as session:
        from storage.crypto.query import active
        if active(session, user_id):
            link = session.query(LinkEntity).filter(
                LinkEntity.user_id == user_id,
                match_bidx(session, user_id, LinkEntity.base_url, LinkEntity.base_url_bidx, "base_url", base_url),
            ).first()
            if link is None:
                link = session.query(LinkEntity).filter_by(base_url=base_url, user_id=None).first()
        else:
            link = session.query(LinkEntity).filter(
                LinkEntity.base_url == base_url,
                or_(LinkEntity.user_id == user_id, LinkEntity.user_id.is_(None)),
            ).first()
        if not link:
            return {"base_url": base_url, "found": False}

        activity = (
            session.query(LinkActivityEntity)
            .filter(
                LinkActivityEntity.user_id == user_id,
                LinkActivityEntity.link_id == link.id,
                match_bidx(session, user_id, LinkActivityEntity.url, LinkActivityEntity.url_bidx, "url", fragless),
            )
            .first()
        )
        if activity is None and fragless == base_url:
            activity = (
                session.query(LinkActivityEntity)
                .filter(
                    LinkActivityEntity.user_id == user_id,
                    LinkActivityEntity.link_id == link.id,
                )
                .order_by(LinkActivityEntity.timestamp.desc())
                .first()
            )

        activity_id = activity.activity_id if activity else None
        download_status = (activity.download_status if activity else None) or link.download_status
        content_key = (activity.content_key if activity else None) or link.content_key
        summary_content_key = (activity.summary_content_key if activity else None) or link.summary_content_key

        return {
            "base_url": base_url,
            "found": True,
            "link_id": link.link_id,
            "activity_id": activity_id,
            "download_status": download_status,
            "content_key": content_key,
            "summary_content_key": summary_content_key,
        }


def mark_download_pending(
    link_id: str,
    *,
    activity_id: Optional[str] = None,
    user_id: Optional[int] = None,
) -> bool:
    """Set one link- or activity-level unit pending and reset its fail count.

    Owner-scoped when user_id is given (legacy shared link rows are allowed).
    Returns False when the link or activity does not exist for that owner.
    """
    with get_db() as session:
        q = session.query(LinkEntity).filter_by(link_id=link_id)
        if user_id is not None:
            q = q.filter(or_(LinkEntity.user_id == user_id, LinkEntity.user_id.is_(None)))
        entity = q.first()
        if entity is None:
            return False
        entity.crawl_fail_count = 0
        if activity_id:
            activity = (
                session.query(LinkActivityEntity)
                .filter_by(
                    user_id=user_id,
                    activity_id=activity_id,
                    link_id=entity.id,
                )
                .first()
            )
            if activity is None:
                return False
            activity.download_status = "pending"
            return True
        entity.download_status = "pending"
        return True


def update_link_download_status(
    link_id: str,
    status: str,
    content_key: Optional[str] = None,
    user_id: Optional[int] = None,
):
    """Update download_status and optionally content_key for a link."""
    with get_db() as session:
        entity = session.query(LinkEntity).filter_by(link_id=link_id).first()
        if not entity:
            return
        if user_id is not None and entity.user_id not in (user_id, None):
            return
        entity.download_status = status
        if content_key is not None:
            entity.content_key = content_key


def update_link_title(link_id: str, title: str):
    """Update title for a link."""
    with get_db() as session:
        entity = session.query(LinkEntity).filter_by(link_id=link_id).first()
        if entity:
            entity.title = title


def update_link_summary_content_key(link_id: str, key: str):
    """Update summary_content_key for a link."""
    with get_db() as session:
        entity = session.query(LinkEntity).filter_by(link_id=link_id).first()
        if entity:
            entity.summary_content_key = key


def update_link_activity_summary_content_key(activity_id: str, key: str):
    """Update summary_content_key for an activity."""
    with get_db() as session:
        activity = session.query(LinkActivityEntity).filter_by(activity_id=activity_id).first()
        if activity:
            activity.summary_content_key = key


def upsert_link_for_download(url: str, user_id: Optional[int] = None) -> dict:
    """Upsert a link by base_url. Enabled tenants get their own row, not a shared plaintext one.

    Explicit downloads reset `crawl_fail_count` so a link that failed past the
    batch threshold can be picked again instead of staying pending forever.
    """
    url = url.split("#")[0]
    base_url = _strip_query(url)
    is_activity_level = (url != base_url)
    with get_db() as session:
        entity = _upsert_link(session, url, None, user_id=user_id)
        activity_id = None
        target_activity = None
        if is_activity_level:
            activities = session.query(LinkActivityEntity).filter(
                match_bidx(session, user_id, LinkActivityEntity.url, LinkActivityEntity.url_bidx, "url", url)
                if user_id is not None else LinkActivityEntity.url == url,
            )
            if user_id is not None:
                activities = activities.filter(LinkActivityEntity.user_id == user_id)
            for act in activities.all():
                act.download_status = "pending"
                if target_activity is None:
                    target_activity = act
                    activity_id = act.activity_id
        else:
            entity.download_status = "pending"
        entity.crawl_fail_count = 0
        raw_source = (target_activity.source if target_activity else None) or entity.source
        source_feed_id = (
            (target_activity.source_feed_id if target_activity else None)
            or entity.source_feed_id
        )
        return {
            'link_id': entity.link_id,
            'base_url': entity.base_url,
            'download_status': 'pending',
            'is_activity_level': is_activity_level,
            'activity_id': activity_id,
            'title': (target_activity.title if target_activity else None) or entity.title,
            'source': 'rss' if raw_source == 'rss' else 'manual',
            'source_feed_id': source_feed_id,
        }


def update_link_activity_download_status(
    url: str,
    status: str,
    content_key: Optional[str] = None,
    user_id: Optional[int] = None,
    link_id: Optional[str] = None,
):
    """Update download_status on activities matching this exact URL (owner-scoped when given)."""
    with get_db() as session:
        q = session.query(LinkActivityEntity)
        if user_id is None:
            q = q.filter(LinkActivityEntity.url == url)
        else:
            q = q.filter(
                LinkActivityEntity.user_id == user_id,
                match_bidx(session, user_id, LinkActivityEntity.url, LinkActivityEntity.url_bidx, "url", url),
            )
            if link_id is not None:
                link = session.query(LinkEntity).filter(
                    LinkEntity.link_id == link_id,
                    or_(LinkEntity.user_id == user_id, LinkEntity.user_id.is_(None)),
                ).first()
                if link is None:
                    return
                q = q.filter(LinkActivityEntity.link_id == link.id)
        for act in q.all():
            act.download_status = status
            if content_key is not None:
                act.content_key = content_key


def update_link_activity_download_status_by_id(
    user_id: Optional[int],
    activity_id: str,
    status: str,
    content_key: Optional[str] = None,
):
    """Update one activity by activity_id, owner-scoped when user_id is given."""
    with get_db() as session:
        q = (
            session.query(LinkActivityEntity)
            .join(LinkEntity, LinkActivityEntity.link_id == LinkEntity.id)
            .filter(LinkActivityEntity.activity_id == activity_id)
        )
        if user_id is not None:
            q = q.filter(
                LinkActivityEntity.user_id == user_id,
                or_(LinkEntity.user_id == user_id, LinkEntity.user_id.is_(None)),
            )
        for act in q.all():
            act.download_status = status
            if content_key is not None:
                act.content_key = content_key


def get_activity_content_key(
    url: str,
    user_id: Optional[int] = None,
    link_id: Optional[str] = None,
) -> Optional[str]:
    """Get content_key from an activity matching this exact URL (owner-scoped when given)."""
    with get_db() as session:
        q = session.query(LinkActivityEntity)
        if user_id is None:
            q = q.filter(LinkActivityEntity.url == url)
        else:
            q = q.filter(
                LinkActivityEntity.user_id == user_id,
                match_bidx(session, user_id, LinkActivityEntity.url, LinkActivityEntity.url_bidx, "url", url),
            )
            if link_id is not None:
                link = session.query(LinkEntity).filter(
                    LinkEntity.link_id == link_id,
                    or_(LinkEntity.user_id == user_id, LinkEntity.user_id.is_(None)),
                ).first()
                if link is None:
                    return None
                q = q.filter(LinkActivityEntity.link_id == link.id)
        act = q.first()
        if act and act.content_key:
            return act.content_key
        return None


def upsert_link_info(
    url: str,
    title: Optional[str] = None,
    published_at: Optional[int] = None,
    source: Optional[str] = None,
    source_feed_id: Optional[str] = None,
) -> None:
    """Upsert LinkEntity only (no activity row). Used by RSS for idempotent refresh.

    `published_at` is only written on first sight (handled inside `_upsert_link`).
    `source` is only filled when currently null.
    """
    with get_db() as session:
        entity = _upsert_link(session, url, title, published_at=published_at)
        if source is not None and entity.source is None:
            entity.source = source
            entity.source_feed_id = source_feed_id


def list_pending_downloads(limit: int, max_fails: int = 5) -> List[dict]:
    """Return links/activities needing download.

    Picks rows where `crawl_fail_count <= max_fails` and either:
      - link-level: (`download_status` IS NULL AND `source` = 'rss') OR `download_status` = 'pending'
      - activity-level: `LinkActivityEntity.download_status` = 'pending'

    The link-level NULL path covers RSS auto-ingest; the 'pending' path covers
    explicit user-triggered downloads. Link-level `user_id` is resolved via the
    earliest activity per link; orphan links with no activity are skipped.
    A unit whose current task is `canceled` is excluded even when its link or
    activity status is still NULL/pending.

    Returns list of dicts: {user_id, link_id, base_url, url, activity_id,
    title, source, source_feed_id}. `activity_id` is None for link-level items.
    """
    results: list[dict] = []

    with get_db() as session:
        link_owner_id = (
            session.query(func.min(LinkActivityEntity.user_id))
            .filter(LinkActivityEntity.link_id == LinkEntity.id)
            .scalar_subquery()
        )
        canceled_link_task = session.query(LinkDownloadTaskEntity).filter(
            LinkDownloadTaskEntity.user_id == link_owner_id,
            LinkDownloadTaskEntity.link_id == LinkEntity.link_id,
            LinkDownloadTaskEntity.activity_id.is_(None),
            LinkDownloadTaskEntity.status == 'canceled',
        ).exists()
        canceled_activity_task = session.query(LinkDownloadTaskEntity).filter(
            LinkDownloadTaskEntity.user_id == LinkActivityEntity.user_id,
            LinkDownloadTaskEntity.link_id == LinkEntity.link_id,
            LinkDownloadTaskEntity.activity_id == LinkActivityEntity.activity_id,
            LinkDownloadTaskEntity.status == 'canceled',
        ).exists()
        # --- Link-level pending ---
        link_rows = (
            session.query(LinkEntity)
            .filter(
                or_(
                    and_(
                        LinkEntity.download_status.is_(None),
                        LinkEntity.source == 'rss',
                    ),
                    LinkEntity.download_status == 'pending',
                ),
                (LinkEntity.crawl_fail_count.is_(None))
                | (LinkEntity.crawl_fail_count <= max_fails),
                ~canceled_link_task,
            )
            .order_by(
                LinkEntity.published_at.desc().nullslast(),
                LinkEntity.id.desc(),
            )
            .limit(limit)
            .all()
        )
        if link_rows:
            link_internal_ids = [link.id for link in link_rows]
            act_user_rows = (
                session.query(
                    LinkActivityEntity.link_id,
                    func.min(LinkActivityEntity.user_id),
                )
                .filter(LinkActivityEntity.link_id.in_(link_internal_ids))
                .group_by(LinkActivityEntity.link_id)
                .all()
            )
            act_user = {row[0]: row[1] for row in act_user_rows}
            for lnk in link_rows:
                uid = act_user.get(lnk.id)
                if uid is None:
                    continue
                results.append({
                    'user_id': uid,
                    'link_id': lnk.link_id,
                    'base_url': lnk.base_url,
                    'url': lnk.base_url,
                    'activity_id': None,
                    'title': lnk.title,
                    'source': 'rss' if lnk.source == 'rss' else 'manual',
                    'source_feed_id': lnk.source_feed_id,
                })

        # --- Activity-level pending ---
        if len(results) < limit:
            remaining = limit - len(results)
            act_rows = (
                session.query(LinkActivityEntity, LinkEntity)
                .join(LinkEntity, LinkActivityEntity.link_id == LinkEntity.id)
                .filter(
                    LinkActivityEntity.download_status == 'pending',
                    (LinkEntity.crawl_fail_count.is_(None))
                    | (LinkEntity.crawl_fail_count <= max_fails),
                    ~canceled_activity_task,
                )
                .order_by(
                    LinkEntity.published_at.desc().nullslast(),
                    LinkActivityEntity.timestamp.desc(),
                )
                .limit(remaining)
                .all()
            )
            for act, lnk in act_rows:
                raw_source = act.source or lnk.source
                results.append({
                    'user_id': act.user_id,
                    'link_id': lnk.link_id,
                    'base_url': lnk.base_url,
                    'url': act.url,
                    'activity_id': act.activity_id,
                    'title': act.title or lnk.title,
                    'source': 'rss' if raw_source == 'rss' else 'manual',
                    'source_feed_id': act.source_feed_id or lnk.source_feed_id,
                })

    return results


def increment_crawl_fail_count(link_id: str) -> None:
    """Bump crawl_fail_count for a link (null treated as 0)."""
    with get_db() as session:
        entity = session.query(LinkEntity).filter_by(link_id=link_id).first()
        if not entity:
            return
        entity.crawl_fail_count = (entity.crawl_fail_count or 0) + 1


def get_content_key_by_activity_id(activity_id: str) -> Optional[str]:
    """Get content_key for a given activity_id.
    Checks activity-level content_key first, then falls back to link-level."""
    with get_db() as session:
        row = (
            session.query(LinkActivityEntity, LinkEntity)
            .join(LinkEntity, LinkActivityEntity.link_id == LinkEntity.id)
            .filter(LinkActivityEntity.activity_id == activity_id)
            .first()
        )
        if not row:
            return None
        act, link = row
        # Activity-level content takes priority
        if act.content_key:
            return act.content_key
        # Fall back to link-level content
        if link.content_key:
            return link.content_key
        return None
