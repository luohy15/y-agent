"""Scheduled action: stage 1 of two-stage RSS pipeline.

For every RssFeed (regardless of feed_type), produce an RSS 2.0 XML document
and upload it to s3://$Y_AGENT_S3_BUCKET/rss/<rss_feed_id>.xml. Stage 2
(`fetch_rss_links`) reads the XML back via feedparser to populate the link
table.

- feed_type='rss': HTTP GET feed.url -> bytes (already XML)
- feed_type='scrape': HTTP GET feed.url -> BeautifulSoup selectors -> render RSS XML
- feed_type='x': official X API v2 user timeline (app-only bearer) -> render RSS XML.
  Each poll merges into the already-staged document (guid dedupe, bounded window) so
  a stage-2 read that lands after the next tick still sees the previous posts;
  `scrape_config.x_since_id` advances only after the S3 write succeeds.

Failures, retry counts, and cooldown all live here; stage 2 has no failure
concept.
"""

import asyncio
import os
import re
import time
from email.utils import format_datetime, parsedate_to_datetime
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

import httpx
from loguru import logger

from storage.service import link as link_service
from storage.service import pipeline_lock as pipeline_lock_service
from storage.service import rss_feed as rss_feed_service

from worker.link_downloader import s3_get, s3_put
from worker.steps._scrape_extract import BROWSER_HEADERS, extract_scrape_items, fetch_html
from worker.steps._wechat_original import extract_wechat_original_url, resolve_scrape_items


LOCK_NAME = "fetch_rss_xml"

FAIL_THRESHOLD = int(os.environ.get("RSS_FAIL_THRESHOLD", 3))
FAIL_COOLDOWN = int(os.environ.get("RSS_FAIL_COOLDOWN_SECONDS", 3600))  # 1 hour


def _in_cooldown(feed) -> bool:
    if (feed.fetch_failure_count or 0) < FAIL_THRESHOLD:
        return False
    last = feed.last_fetched_at
    if not last:
        return False
    try:
        last_ms = int(datetime.fromisoformat(last).timestamp() * 1000)
    except ValueError:
        return False
    return int(time.time() * 1000) < last_ms + FAIL_COOLDOWN * 1000


def _xml_s3_key(user_id: int, rss_feed_id: str) -> str:
    from storage.crypto.blob import rss_object_key
    from storage.database.base import get_db
    with get_db() as session:
        return rss_object_key(user_id, rss_feed_id, session)


# Stage 2 reads thread identity back from the staged XML. The namespace keeps
# these host-only fields from colliding with any upstream feed's extensions.
Y_RSS_NS = "https://yovy.app/ns/rss"


def _build_rss_xml(feed, items: list[dict]) -> bytes:
    """Render a minimal RSS 2.0 XML document. ElementTree handles escaping."""
    rss = ET.Element("rss", {"version": "2.0", "xmlns:y": Y_RSS_NS})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = feed.title or feed.url
    ET.SubElement(channel, "link").text = feed.url
    ET.SubElement(channel, "description").text = ""
    ET.SubElement(channel, "lastBuildDate").text = format_datetime(
        datetime.now(timezone.utc),
    )

    for it in items:
        url = it.get("url")
        if not url:
            continue
        guid = it.get("guid") or url
        item_el = ET.SubElement(channel, "item")
        title = it.get("title") or url
        ET.SubElement(item_el, "title").text = title
        ET.SubElement(item_el, "link").text = url
        ET.SubElement(item_el, "guid", {"isPermaLink": "true"}).text = guid
        published_at = it.get("published_at")
        if published_at:
            dt = datetime.fromtimestamp(published_at / 1000, tz=timezone.utc)
            ET.SubElement(item_el, "pubDate").text = format_datetime(dt)
        thread_id = it.get("thread_id")
        if thread_id is not None:
            ET.SubElement(item_el, "y:threadId").text = str(thread_id)
        post_order = it.get("post_order")
        if post_order is not None:
            ET.SubElement(item_el, "y:postId").text = str(post_order)

    return ET.tostring(rss, encoding="utf-8", xml_declaration=True)


X_API_BASE_URL = "https://api.x.com/2"
X_STAGED_ITEM_LIMIT = 200
_X_HOSTS = {"x.com", "twitter.com", "mobile.twitter.com"}
_X_RESERVED_HANDLES = {
    "i", "home", "explore", "search", "settings", "notifications", "messages",
    "compose", "intent", "share", "hashtag", "login", "signup",
}


def _x_handle(url: str) -> Optional[str]:
    """Return the profile handle of an X/Twitter profile URL, else None."""
    candidate = url.strip()
    if "://" not in candidate:
        candidate = f"https://{candidate}"
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host not in _X_HOSTS:
        return None
    segments = [segment for segment in parsed.path.split("/") if segment]
    if not segments:
        return None
    handle = segments[0]
    if len(segments) > 1 and segments[1].lower() in ("status", "statuses"):
        return None
    if handle.lower() in _X_RESERVED_HANDLES:
        return None
    if not re.fullmatch(r"[A-Za-z0-9_]{1,15}", handle):
        return None
    return handle


def _x_created_ms(value: Optional[str]) -> Optional[int]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1000)


def _as_int(value) -> Optional[int]:
    text = str(value).strip() if value is not None else ""
    return int(text) if text.isdigit() else None


def _x_items(posts: list[dict], handle: str) -> list[dict]:
    items = []
    for post in posts or []:
        post_id = post.get("id")
        if not post_id:
            continue
        url = f"https://x.com/{handle}/status/{post_id}"
        text = " ".join((post.get("text") or "").split())
        items.append({
            "guid": url,
            "url": url,
            "title": text or url,
            "published_at": _x_created_ms(post.get("created_at")),
            "thread_id": post.get("conversation_id") or None,
            "post_order": _as_int(post_id),
        })
    return items


def _x_newest_id(posts: list[dict]) -> Optional[str]:
    ids = [int(post["id"]) for post in posts or []
           if str(post.get("id") or "").isdigit()]
    return str(max(ids)) if ids else None


def _x_next_config(config: Optional[dict], newest_id: Optional[str]) -> Optional[dict]:
    """Merged scrape_config for the next poll, or None when nothing new arrived."""
    if not newest_id:
        return None
    return {**(config or {}), "x_since_id": newest_id}


def _xml_previous_items(xml: Optional[bytes]) -> list[dict]:
    """Read the items already staged under rss/<feed_id>.xml."""
    if not xml:
        return []
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        logger.warning("fetch_rss_xml staged xml is not parseable; rebuilding from this poll")
        return []
    items = []
    for item_el in root.iter("item"):
        link = (item_el.findtext("link") or "").strip()
        guid = (item_el.findtext("guid") or "").strip()
        if not link and not guid:
            continue
        published_at = None
        raw_date = item_el.findtext("pubDate")
        if raw_date:
            try:
                parsed = parsedate_to_datetime(raw_date)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                published_at = int(parsed.timestamp() * 1000)
            except (TypeError, ValueError):
                published_at = None
        items.append({
            "guid": guid or link,
            "url": link or guid,
            "title": item_el.findtext("title") or link or guid,
            "published_at": published_at,
            # Old staged documents predate this namespace; missing tags stay None.
            "thread_id": item_el.findtext(f"{{{Y_RSS_NS}}}threadId") or None,
            "post_order": _as_int(item_el.findtext(f"{{{Y_RSS_NS}}}postId")),
        })
    return items


def _merge_items(new_items: list[dict], previous_items: list[dict]) -> list[dict]:
    """Newest-first, guid-deduped union bounded to X_STAGED_ITEM_LIMIT.

    New items win on a duplicate guid so an edited post keeps its latest text.
    """
    merged: dict[str, dict] = {}
    for item in [*new_items, *previous_items]:
        key = item.get("guid") or item.get("url")
        if not key or key in merged:
            continue
        merged[key] = item
    ordered = sorted(
        merged.values(),
        key=lambda item: item.get("published_at") or 0,
        reverse=True,
    )
    return ordered[:X_STAGED_ITEM_LIMIT]


def _x_headers(bearer: str) -> dict:
    return {"Authorization": f"Bearer {bearer}"}


async def _x_lookup_user(client: httpx.AsyncClient, bearer: str, handle: str) -> Optional[dict]:
    try:
        resp = await client.get(
            f"{X_API_BASE_URL}/users/by/username/{handle}",
            headers=_x_headers(bearer),
            params={"user.fields": "name,username"},
        )
    except Exception as e:
        logger.error("fetch_rss_xml x user lookup error for {}: {}", handle, e)
        return None
    if resp.status_code >= 400:
        logger.error("fetch_rss_xml x user lookup HTTP {} for {}: {}",
                     resp.status_code, handle, resp.text[:200])
        return None
    try:
        return resp.json().get("data")
    except ValueError:
        logger.error("fetch_rss_xml x user lookup non-json response for {}", handle)
        return None


async def _x_search_posts(client: httpx.AsyncClient, bearer: str, handle: str,
                          since_id: Optional[str], limit: int) -> Optional[list[dict]]:
    """Fallback when the app-only bearer is rejected on the user timeline."""
    params = {
        "query": f"from:{handle} -is:retweet",
        "max_results": limit,
        "post.fields": "created_at,conversation_id",
    }
    if since_id:
        params["since_id"] = since_id
    try:
        resp = await client.get(
            f"{X_API_BASE_URL}/tweets/search/recent",
            headers=_x_headers(bearer), params=params,
        )
    except Exception as e:
        logger.error("fetch_rss_xml x search error for {}: {}", handle, e)
        return None
    if resp.status_code >= 400:
        logger.error("fetch_rss_xml x search HTTP {} for {}: {}",
                     resp.status_code, handle, resp.text[:200])
        return None
    try:
        return resp.json().get("data") or []
    except ValueError:
        logger.error("fetch_rss_xml x search non-json response for {}", handle)
        return None


async def _x_posts(client: httpx.AsyncClient, bearer: str, x_user_id: str, handle: str,
                   since_id: Optional[str], limit: int) -> Optional[list[dict]]:
    params = {
        "max_results": limit,
        "exclude": "retweets",
        "post.fields": "created_at,conversation_id",
    }
    if since_id:
        params["since_id"] = since_id
    try:
        resp = await client.get(
            f"{X_API_BASE_URL}/users/{x_user_id}/tweets",
            headers=_x_headers(bearer), params=params,
        )
    except Exception as e:
        logger.error("fetch_rss_xml x timeline error for {}: {}", handle, e)
        return None
    if resp.status_code in (401, 403):
        logger.warning("fetch_rss_xml x timeline rejected HTTP {} for {}; trying recent search",
                       resp.status_code, handle)
        return await _x_search_posts(client, bearer, handle, since_id, limit)
    if resp.status_code >= 400:
        logger.error("fetch_rss_xml x timeline HTTP {} for {}: {}",
                     resp.status_code, handle, resp.text[:200])
        return None
    try:
        return resp.json().get("data") or []
    except ValueError:
        logger.error("fetch_rss_xml x timeline non-json response for {}", handle)
        return None


async def _x_to_xml(client: httpx.AsyncClient, user_id: int, feed, bearer: str):
    """Return (xml, config, newest_id).

    xml is None when the fetch failed; an empty poll returns (None, config, None)
    so the caller keeps the already-staged document.
    """
    handle = _x_handle(feed.url)
    if not handle:
        logger.error("fetch_rss_xml feed={} is not an X profile url: {}",
                     feed.rss_feed_id, feed.url)
        return None, None, None

    config = dict(feed.scrape_config or {})
    config.setdefault("x_handle", handle)
    x_user_id = config.get("x_user_id")
    if not x_user_id:
        user = await _x_lookup_user(client, bearer, handle)
        if not user or not user.get("id"):
            return None, None, None
        x_user_id = user["id"]
        config["x_user_id"] = x_user_id
        config["x_handle"] = handle
        title = None if feed.title else (user.get("name") or handle)
        try:
            updated = rss_feed_service.update_feed(
                user_id, feed.rss_feed_id, title=title, scrape_config=config,
            )
        except Exception:
            logger.exception("fetch_rss_xml feed={} x config write failed", feed.rss_feed_id)
            updated = None
        if updated is not None:
            feed = updated
        elif title:
            feed.title = title

    since_id = config.get("x_since_id")
    posts = await _x_posts(
        client, bearer, x_user_id, handle, since_id,
        limit=20 if not since_id else 100,
    )
    if posts is None:
        return None, None, None

    new_items = _x_items(posts, handle)
    if not new_items:
        return None, config, None

    try:
        previous_xml = s3_get(_xml_s3_key(user_id, feed.rss_feed_id))
    except Exception:
        logger.exception("fetch_rss_xml feed={} staged xml read failed", feed.rss_feed_id)
        return None, None, None

    merged = _merge_items(new_items, _xml_previous_items(previous_xml))
    return _build_rss_xml(feed, merged), config, _x_newest_id(posts)


async def _fetch_rss_xml(client: httpx.AsyncClient, url: str) -> Optional[bytes]:
    try:
        resp = await client.get(url, follow_redirects=True)
    except Exception as e:
        logger.error("fetch_rss_xml fetch error for {}: {}", url, e)
        return None
    if resp.status_code >= 400:
        logger.error("fetch_rss_xml HTTP {} for {}", resp.status_code, url)
        return None
    return resp.content


async def _resolve_wechat_originals(client: httpx.AsyncClient, user_id: int, feed, items: list[dict]) -> list[dict]:
    """Rewrite new scrape items to their canonical original WeChat links."""
    previous_items: list[dict] = []
    try:
        previous_xml = s3_get(_xml_s3_key(user_id, feed.rss_feed_id))
        previous_items = _xml_previous_items(previous_xml)
    except Exception:
        logger.exception("fetch_rss_xml feed={} staged xml read failed", feed.rss_feed_id)
    previous_guids = {
        (item.get("guid") or item.get("url"))
        for item in previous_items
        if item.get("guid") or item.get("url")
    }
    existing_urls = set()
    unresolved = []
    for item in items:
        original = item.get("url")
        if not original:
            continue
        guid = item.get("guid") or original
        if guid in previous_guids:
            continue
        try:
            found = bool(link_service.resolve_url(user_id, original).get("found"))
        except Exception:
            logger.exception(
                "fetch_rss_xml feed={} resolve_url failed url={}",
                feed.rss_feed_id, original,
            )
            found = False
        if found:
            existing_urls.add(original)
        else:
            unresolved.append(original)

    resolved_urls: dict[str, Optional[str]] = {}
    if unresolved:
        async def resolve_one(original: str):
            try:
                article_html = await fetch_html(client, original)
                if article_html is None:
                    return original, None
                return original, extract_wechat_original_url(article_html)
            except Exception:
                logger.exception(
                    "fetch_rss_xml feed={} wechat original resolve failed url={}",
                    feed.rss_feed_id, original,
                )
                return original, None

        pairs = await asyncio.gather(*(resolve_one(url) for url in unresolved))
        resolved_urls = {url: wechat for url, wechat in pairs if wechat}

    return resolve_scrape_items(items, previous_items, existing_urls, resolved_urls)


async def _scrape_to_xml(client: httpx.AsyncClient, user_id: int, feed) -> Optional[bytes]:
    if not feed.scrape_config or not feed.scrape_config.get('item_selector'):
        logger.error("fetch_rss_xml feed={} missing item_selector", feed.rss_feed_id)
        return None

    html = await fetch_html(client, feed.url)
    if html is None:
        return None

    try:
        items = extract_scrape_items(feed, html)
    except Exception:
        logger.exception("fetch_rss_xml feed={} parse error", feed.rss_feed_id)
        raise

    if feed.scrape_config.get("resolve_wechat_original") is True:
        items = await _resolve_wechat_originals(client, user_id, feed, items)

    return _build_rss_xml(feed, items)


async def _process_feed(client: httpx.AsyncClient, user_id: int, feed) -> dict:
    if _in_cooldown(feed):
        return {"feed_id": feed.rss_feed_id, "skipped": "cooldown"}

    feed_type = feed.feed_type or 'rss'
    x_config: Optional[dict] = None
    x_newest_id: Optional[str] = None
    try:
        if feed_type == 'rss':
            xml = await _fetch_rss_xml(client, feed.url)
        elif feed_type == 'scrape':
            xml = await _scrape_to_xml(client, user_id, feed)
        elif feed_type == 'x':
            bearer = (os.environ.get("X_API_BEARER_TOKEN") or "").strip()
            if not bearer:
                logger.warning("fetch_rss_xml feed={} skipped: X_API_BEARER_TOKEN is not set",
                               feed.rss_feed_id)
                return {"feed_id": feed.rss_feed_id, "skipped": "no x bearer token"}
            xml, x_config, x_newest_id = await _x_to_xml(client, user_id, feed, bearer)
            if xml is None and x_config is not None:
                rss_feed_service.record_fetch_success(feed.rss_feed_id)
                logger.info("fetch_rss_xml feed={} x poll empty; staged xml kept",
                            feed.rss_feed_id)
                return {"feed_id": feed.rss_feed_id, "skipped": "no new x posts"}
        else:
            rss_feed_service.record_fetch_failure(feed.rss_feed_id)
            return {"feed_id": feed.rss_feed_id, "error": f"unknown feed_type {feed_type}"}
    except Exception as e:
        logger.exception("fetch_rss_xml feed={} build error", feed.rss_feed_id)
        rss_feed_service.record_fetch_failure(feed.rss_feed_id)
        return {"feed_id": feed.rss_feed_id, "error": str(e)}

    if xml is None:
        rss_feed_service.record_fetch_failure(feed.rss_feed_id)
        return {"feed_id": feed.rss_feed_id, "error": "no xml"}

    try:
        s3_put(_xml_s3_key(user_id, feed.rss_feed_id), xml, content_type="application/rss+xml")
    except Exception as e:
        logger.exception("fetch_rss_xml feed={} s3 upload error", feed.rss_feed_id)
        rss_feed_service.record_fetch_failure(feed.rss_feed_id)
        return {"feed_id": feed.rss_feed_id, "error": f"s3 upload error: {e}"}

    if feed_type == 'x':
        next_config = _x_next_config(x_config, x_newest_id)
        if next_config is not None:
            try:
                rss_feed_service.update_feed(
                    user_id, feed.rss_feed_id, scrape_config=next_config,
                )
            except Exception:
                logger.exception("fetch_rss_xml feed={} x since_id write failed",
                                 feed.rss_feed_id)

    rss_feed_service.record_fetch_success(feed.rss_feed_id)
    logger.info("fetch_rss_xml feed={} user={} type={} bytes={}",
                feed.rss_feed_id, user_id, feed_type, len(xml))
    return {"feed_id": feed.rss_feed_id, "bytes": len(xml)}


async def handle_fetch_rss_xml() -> dict:
    if not pipeline_lock_service.try_acquire_lock(LOCK_NAME):
        logger.info("fetch_rss_xml: lock held, skipping")
        return {"status": "skip", "action": LOCK_NAME, "reason": "lock held"}

    try:
        feeds = rss_feed_service.list_all_feeds()
        logger.info("fetch_rss_xml: scanning {} feeds", len(feeds))
        if not feeds:
            return {"status": "ok", "action": LOCK_NAME, "feeds": 0}

        rate_limit = int(os.environ.get("RSS_FETCH_RATE_LIMIT", 10))
        semaphore = asyncio.Semaphore(rate_limit)
        timeout = int(os.environ.get("RSS_FETCH_TIMEOUT", 20))

        async with httpx.AsyncClient(timeout=timeout, headers=BROWSER_HEADERS) as client:
            async def guarded(user_id, feed):
                async with semaphore:
                    try:
                        return await _process_feed(client, user_id, feed)
                    except Exception as e:
                        logger.exception("fetch_rss_xml feed={} unexpected error", feed.rss_feed_id)
                        try:
                            rss_feed_service.record_fetch_failure(feed.rss_feed_id)
                        except Exception:
                            logger.exception("fetch_rss_xml feed={} record_fetch_failure failed", feed.rss_feed_id)
                        return {"feed_id": feed.rss_feed_id, "error": str(e)}

            results = await asyncio.gather(
                *(guarded(user_id, feed) for user_id, feed in feeds)
            )

        errors = [r for r in results if r.get("error")]
        out = {"status": "ok", "action": LOCK_NAME, "feeds": len(feeds)}
        if errors:
            out["errors"] = errors
        return out
    finally:
        pipeline_lock_service.release_lock(LOCK_NAME)
