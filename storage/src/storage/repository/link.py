"""Function-based link repository using SQLAlchemy sessions."""

from collections import OrderedDict
from typing import Callable, List, Optional, Set
from urllib.parse import urlsplit

from sqlalchemy import and_, func, or_
from sqlalchemy.exc import IntegrityError
from loguru import logger

from storage.entity.link import LinkEntity, LinkActivityEntity
from storage.entity.entity_tag import EntityTagEntity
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
) -> List[LinkActivity]:
    with get_db() as session:
        q = (
            session.query(LinkActivityEntity, LinkEntity)
            .join(LinkEntity, LinkActivityEntity.link_id == LinkEntity.id)
            .filter(LinkActivityEntity.user_id == user_id)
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
        q = apply_time_filter(q, LinkActivityEntity.created_at, on=created_on, from_=created_from, to=created_to, tz=tz)
        q = apply_time_filter(q, LinkActivityEntity.updated_at, on=updated_on, from_=updated_from, to=updated_to, tz=tz)
        if query:
            q = _apply_link_text_query(session, q, user_id, query)
        if source_feed_id is not None or source is not None:
            # Feed/source lists keep an X thread contiguous: rows sharing a
            # thread_id are ordered by post id inside the block, and blocks are
            # ordered by the thread's earliest visible post. Rows without thread
            # data are their own single-row thread.
            thread_key = func.coalesce(LinkEntity.thread_id, LinkEntity.link_id)
            row_time = func.coalesce(LinkEntity.published_at, LinkActivityEntity.timestamp)
            thread_anchor = func.min(row_time).over(partition_by=thread_key)
            q = q.order_by(
                thread_anchor.desc(),
                thread_key,
                LinkEntity.post_order.asc().nullslast(),
                row_time.desc(),
                LinkActivityEntity.id.desc(),
            )
        else:
            # Only the plain library list honors `order`; a feed/source list
            # keeps its X-thread grouping (todo 4774 D6).
            if order == "asc":
                q = q.order_by(LinkActivityEntity.timestamp.asc())
            else:
                q = q.order_by(LinkActivityEntity.timestamp.desc())
        # Fetch extra rows to account for dedup filtering
        q = q.offset(offset)
        results: List[LinkActivity] = []
        # Skip repeat visits to the exact activity URL within 5 min, not other URLs sharing a base or title.
        last_ts_url: dict[str, int] = {}
        window_ms = 5 * 60 * 1000
        for act, lnk in q.yield_per(200):
            prev_url = last_ts_url.get(act.url)
            if prev_url is not None and abs(prev_url - act.timestamp) < window_ms:
                continue
            last_ts_url[act.url] = act.timestamp
            results.append(_row_to_dto(act, lnk))
            if len(results) >= limit:
                break
        return results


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


def save_link(
    user_id: int,
    url: str,
    title: Optional[str],
    timestamp: int,
    published_at: Optional[int] = None,
) -> LinkActivity:
    with get_db() as session:
        link = _upsert_link(session, url, title, published_at=published_at, user_id=user_id)
        # Dedup: same user, timestamp, link, and exact URL. A timestamp alone
        # must never return another URL's activity.
        existing = session.query(LinkActivityEntity).filter(
            LinkActivityEntity.user_id == user_id,
            LinkActivityEntity.timestamp == timestamp,
            LinkActivityEntity.link_id == link.id,
            match_bidx(session, user_id, LinkActivityEntity.url, LinkActivityEntity.url_bidx, "url", url),
        ).first()
        if existing:
            return _row_to_dto(existing, link)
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
    beside it. Another feed's RSS row for the same link is reused and keeps its
    source_feed_id. Alias URL rewrite updates this owner's rss activities on the
    link. `thread_id` / `post_order` are written when provided (X ingest and its
    backfill), overwriting older NULL or stale values. The bool indicates whether
    a new activity row was created.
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

    Upserts the LinkEntity then always appends a LinkActivityEntity with
    `source='fetch'` (activity-level only — link-level `source` drives RSS auto-download
    and is deliberately left untouched). Unlike `save_link`, there is no
    `(user_id, timestamp)` dedup: each interactive fetch is a genuine visit event.
    """
    with get_db() as session:
        link = _upsert_link(session, url, title, published_at=None, user_id=user_id)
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

    New `link_id`s are minted against the ids already stored, so a batch no longer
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

        # 5. Bulk insert new activities (dedup within batch by timestamp too)
        count = 0
        seen_ts: Set[int] = set()
        new_items: List[dict] = []
        for item in links:
            if item['timestamp'] not in existing_ts and item['timestamp'] not in seen_ts:
                seen_ts.add(item['timestamp'])
                new_items.append(item)
        activity_ids = _batch_generate_long_ids(len(new_items))
        for i, item in enumerate(new_items):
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


def get_links_by_ids(link_ids: List[str]) -> List[LinkEntity]:
    """Fetch LinkEntity rows by link_id list."""
    if not link_ids:
        return []
    with get_db() as session:
        return session.query(LinkEntity).filter(LinkEntity.link_id.in_(link_ids)).all()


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


def update_link_download_status(link_id: str, status: str, content_key: Optional[str] = None):
    """Update download_status and optionally content_key for a link."""
    with get_db() as session:
        entity = session.query(LinkEntity).filter_by(link_id=link_id).first()
        if not entity:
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
    """Upsert a link by base_url. Enabled tenants get their own row, not a shared plaintext one."""
    url = url.split("#")[0]
    base_url = _strip_query(url)
    is_activity_level = (url != base_url)
    with get_db() as session:
        entity = _upsert_link(session, url, None, user_id=user_id)
        activity_id = None
        if is_activity_level:
            activities = session.query(LinkActivityEntity).filter(
                match_bidx(session, user_id, LinkActivityEntity.url, LinkActivityEntity.url_bidx, "url", url)
                if user_id is not None else LinkActivityEntity.url == url,
            )
            if user_id is not None:
                activities = activities.filter(LinkActivityEntity.user_id == user_id)
            for act in activities.all():
                act.download_status = "pending"
                if activity_id is None:
                    activity_id = act.activity_id
        else:
            entity.download_status = "pending"
        return {
            'link_id': entity.link_id,
            'base_url': entity.base_url,
            'download_status': 'pending',
            'is_activity_level': is_activity_level,
            'activity_id': activity_id,
        }


def update_link_activity_download_status(url: str, status: str, content_key: Optional[str] = None):
    """Update download_status on all activities matching this exact URL."""
    with get_db() as session:
        activities = session.query(LinkActivityEntity).filter_by(url=url).all()
        for act in activities:
            act.download_status = status
            if content_key is not None:
                act.content_key = content_key


def get_activity_content_key(url: str) -> Optional[str]:
    """Get content_key from an activity matching this exact URL."""
    with get_db() as session:
        act = session.query(LinkActivityEntity).filter_by(url=url).first()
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

    Returns list of dicts: {user_id, link_id, base_url, url, activity_id, source_feed_id}.
    `activity_id` is None for link-level items. `source_feed_id` is set only on
    link-level rows (the link's own feed); activity-level rows always carry None.
    """
    results: list[dict] = []

    with get_db() as session:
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
                )
                .order_by(
                    LinkEntity.published_at.desc().nullslast(),
                    LinkActivityEntity.timestamp.desc(),
                )
                .limit(remaining)
                .all()
            )
            for act, lnk in act_rows:
                results.append({
                    'user_id': act.user_id,
                    'link_id': lnk.link_id,
                    'base_url': lnk.base_url,
                    'url': act.url,
                    'activity_id': act.activity_id,
                    'source_feed_id': None,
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
