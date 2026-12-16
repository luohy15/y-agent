"""Scheduled action: download a batch of queued link download tasks.

Mirrors alpha_vantage_news's step2_content_crawler: acquires a pipeline lock,
claims queued task rows (manual before RSS), downloads them in-process with
bounded concurrency, writes content through the shared link storage service,
commits terminal state on the task row, and self-invokes if work remains or the
wall-clock budget stopped new items.
"""

import asyncio
import json
import os
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

from loguru import logger

from storage.repository.link_download_task import ERROR_CODES, normalize_download_error
from storage.service import link_content as link_content_service
from storage.service import link_download as link_download_service
from storage.service import pipeline_lock as pipeline_lock_service

from worker.downloaders.sources import extract_title, fetch_url
from worker.link_downloader import s3_get
from worker.steps._feed_body import feed_markdown, index_feed_entries, select_feed_body


LOCK_NAME = "batch_download_links"
DEFAULT_BATCH_SIZE = 50
DEFAULT_RATE_LIMIT = 10
DEFAULT_DOWNLOAD_TIMEOUT = 120
DEFAULT_BATCH_BUDGET = 700
BILIBILI_MIN_TIMEOUT = 270
DOWNLOAD_ATTEMPTS = 2
LOCK_TTL_SECONDS = 960

_VIDEO_HOSTS = ('youtube.com', 'youtu.be')


def _is_video_url(url: str) -> bool:
    host = (urlsplit(url).hostname or '').lower()
    return any(host == suffix or host.endswith('.' + suffix) for suffix in _VIDEO_HOSTS)


def _is_bilibili_url(url: str) -> bool:
    return "bilibili.com" in (url or "").lower()


def _item_timeout(url: str, timeout: int) -> int:
    if _is_bilibili_url(url):
        return max(timeout, BILIBILI_MIN_TIMEOUT)
    return timeout


def _feed_fast_path(item: dict, options: dict | None = None) -> bool:
    """True when the RSS staged-feed body may be used instead of a page fetch."""
    opts = options if isinstance(options, dict) else {}
    if opts.get("refresh"):
        return False
    if (item.get("source") or "manual") != "rss":
        return False
    if _is_video_url(item.get("url") or ""):
        return False
    if item.get("activity_id"):
        return False
    if not item.get("source_feed_id"):
        return False
    return True


def _markdown_from_feed(item: dict, feed_indexes: dict | None) -> str | None:
    """Return feed markdown for a link-level RSS item, or None to page-fetch."""
    if _is_video_url(item.get("url") or ""):
        return None
    if item.get("activity_id") or not feed_indexes:
        return None
    feed_id = item.get("source_feed_id")
    if not feed_id:
        return None
    entry = feed_indexes.get(feed_id, {}).get(item.get("base_url") or "")
    if entry is None:
        return None
    html = select_feed_body(entry)
    if not html:
        return None
    title = entry.get("title") or item.get("url")
    return feed_markdown(title, item["url"], html)


async def _index_feed(feed_id: str, user_id: int) -> dict:
    """Index one staged feed. Missing or bad XML is an empty index (page fetch)."""
    from storage.crypto.blob import rss_object_key
    from storage.database.base import get_db
    with get_db() as session:
        key = rss_object_key(user_id, feed_id, session)
    try:
        xml = await asyncio.to_thread(s3_get, key)
    except Exception as e:
        logger.warning("batch_download_links feed xml read failed feed={}: {}", feed_id, e)
        return {}
    if not xml:
        return {}
    try:
        return index_feed_entries(xml)
    except Exception as e:
        logger.warning("batch_download_links feed xml index failed feed={}: {}", feed_id, e)
        return {}


async def _load_feed_indexes(pending: list[dict]) -> dict:
    feed_ids: list[str] = []
    owners: dict[str, int] = {}
    seen: set[str] = set()
    for item in pending:
        if not _feed_fast_path(item, item.get("options")):
            continue
        feed_id = item.get("source_feed_id")
        if feed_id and feed_id not in seen:
            seen.add(feed_id)
            feed_ids.append(feed_id)
            owners[feed_id] = item["user_id"]
    if not feed_ids:
        return {}
    pairs = await asyncio.gather(*(_index_feed(feed_id, owners[feed_id]) for feed_id in feed_ids))
    return dict(zip(feed_ids, pairs, strict=True))


async def _download_attempt(
    item: dict,
    url: str,
    timeout: int,
    feed_indexes: dict | None,
    attempt: int,
    options: dict | None = None,
) -> dict | None:
    """Run one download attempt in-process and return its fetched content.

    A usable feed body is returned as-is; a feed failure does not fall through
    to a page fetch in the same attempt. S3 storage and the terminal commit
    happen in `_download_one` after the run-active check.
    """
    user_id = item["user_id"]
    link_id = item["link_id"]
    opts = options if isinstance(options, dict) else {}
    attempt_timeout = _item_timeout(url, timeout)
    try:
        markdown = (
            _markdown_from_feed(item, feed_indexes)
            if _feed_fast_path(item, opts)
            else None
        )
        if markdown is not None:
            method = "feed"
        else:
            markdown, method = await asyncio.wait_for(
                fetch_url(user_id, url, options=opts),
                timeout=attempt_timeout,
            )
        title = extract_title(markdown) or None
        return {
            "status": "done",
            "title": title,
            "content": markdown,
            "method_used": method,
        }
    except asyncio.TimeoutError:
        logger.warning(
            "batch_download_links attempt {}/{} timed out for link={} url={} after {}s",
            attempt, DOWNLOAD_ATTEMPTS, link_id, url, attempt_timeout,
        )
        return {
            "status": "failed",
            "title": None,
            "content": None,
            "method_used": None,
            "error": f"Download timed out after {attempt_timeout}s",
            "error_code": "timeout",
        }
    except Exception as e:
        logger.exception(
            "batch_download_links attempt {}/{} crashed for link={} url={}: {}",
            attempt, DOWNLOAD_ATTEMPTS, link_id, url, e,
        )
        return {
            "status": "failed",
            "title": None,
            "content": None,
            "method_used": None,
            "error": str(e),
            "error_code": None,
        }


async def _download_one(item: dict, timeout: int, feed_indexes: dict | None = None) -> str:
    """Claim and download a single queued task, then commit its terminal state.

    Each picked task gets up to DOWNLOAD_ATTEMPTS immediate attempts; the
    failure counter and terminal status are written once, after the last one.
    Returns 'success', 'error' or 'canceled'.
    """
    user_id = item["user_id"]
    task_id = item["task_id"]
    task = link_download_service.claim_task(user_id, task_id)
    if task is None:
        logger.info(
            "batch_download_links skipped non-queued task={} link={}",
            task_id, item.get("link_id"),
        )
        return "canceled"
    task_id = task["task_id"]
    started_at = task.get("started_at")
    link_id = task.get("link_id") or item.get("link_id")
    activity_id = task.get("activity_id") or None
    url = task.get("url") or item.get("url")
    options = task.get("options")
    work_item = {
        **item,
        "user_id": user_id,
        "link_id": link_id,
        "activity_id": activity_id,
        "url": url,
        "source": task.get("source"),
        "source_feed_id": task.get("source_feed_id"),
        "title": task.get("title"),
        "options": options,
    }
    if not link_download_service.is_run_active(user_id, task_id, started_at):
        logger.info("batch_download_links skipped canceled task={} link={}", task_id, link_id)
        return "canceled"

    last_error = None
    last_error_code = None
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        if not link_download_service.is_run_active(user_id, task_id, started_at):
            logger.info(
                "batch_download_links canceled before attempt {}/{} task={} link={}",
                attempt, DOWNLOAD_ATTEMPTS, task_id, link_id,
            )
            return "canceled"
        result = await _download_attempt(
            work_item, url, timeout, feed_indexes, attempt, options=options,
        )
        if result is not None and result.get("status") == "done":
            if not link_download_service.is_run_active(user_id, task_id, started_at):
                logger.info(
                    "batch_download_links discarded result for canceled task={} link={} url={}",
                    task_id, link_id, url,
                )
                return "canceled"
            try:
                staged = await asyncio.to_thread(
                    link_content_service.write_link_content_object,
                    user_id,
                    link_id=link_id,
                    activity_id=activity_id,
                    url=url,
                    content=result["content"],
                    force=bool((options or {}).get("refresh", False)),
                )
            except Exception as e:
                logger.exception(
                    "batch_download_links content write failed link={} url={}: {}",
                    link_id, url, e,
                )
                result = {
                    "status": "failed",
                    "title": None,
                    "content": None,
                    "method_used": None,
                    "error": str(e),
                    "error_code": None,
                }
            else:
                final_title = staged.get("title") or result.get("title")
                if not link_download_service.mark_done(
                    user_id,
                    task_id,
                    started_at=started_at,
                    title=final_title,
                    content_key=staged.get("content_key"),
                    fresh=not staged.get("reused"),
                ):
                    logger.info(
                        "batch_download_links canceled before done write task={} link={} url={}",
                        task_id, link_id, url,
                    )
                    return "canceled"
                logger.info(
                    "batch_download_links ok link={} url={} method={} path={} title={!r} attempt={}/{}",
                    link_id, url, result.get("method_used"), staged.get("content_key"),
                    (final_title or "")[:80], attempt, DOWNLOAD_ATTEMPTS,
                )
                return "success"
        method = None if result is None else result.get("method_used")
        reason = "crashed" if result is None else result.get("error")
        last_error = reason
        last_error_code = None if result is None else result.get("error_code")
        logger.warning(
            "batch_download_links attempt {}/{} failed link={} url={} method={}: {}",
            attempt, DOWNLOAD_ATTEMPTS, link_id, url, method, reason,
        )
        effective_code = last_error_code
        if effective_code not in ERROR_CODES:
            effective_code = normalize_download_error(reason)[0]
        if effective_code == "auth":
            logger.info(
                "batch_download_links skipping retry after auth failure link={} url={}",
                link_id, url,
            )
            break

    recorded = link_download_service.mark_failed(
        user_id, task_id, detail=last_error, error_code=last_error_code,
        started_at=started_at,
    )
    if not recorded:
        logger.info(
            "batch_download_links canceled before failure write task={} link={} url={}",
            task_id, link_id, url,
        )
        return "canceled"
    return "error"


def _required_budget(
    item: dict,
    url: str,
    timeout: int,
    feed_indexes: dict | None,
    options: dict | None = None,
) -> int:
    if _feed_fast_path(item, options) and _markdown_from_feed(item, feed_indexes) is not None:
        return 0
    return _item_timeout(url, timeout) * DOWNLOAD_ATTEMPTS


def _budget_allows(index: int, now: float, required: int, deadline: float | None) -> bool:
    """Whether a task can start now; the batch's first task always runs once."""
    if deadline is None or index == 0:
        return True
    return now + required <= deadline


def _needs_continuation(deferred: int, picked: int, batch_size: int, has_queued: bool) -> bool:
    if has_queued or deferred:
        return True
    return batch_size > 0 and picked >= batch_size


async def run_batch_items(
    pending: list[dict],
    *,
    rate_limit: int,
    timeout: int,
    feed_indexes: dict | None,
    budget_deadline: float | None,
    now_fn=time.monotonic,
    required_fn=None,
) -> list[str]:
    """Run pending items with concurrency and wall-clock budget.

    Before starting a new item, reserve its full retry budget; when it does
    not fit before `budget_deadline`, return `deferred` so the batch stops
    launching new work and self-invokes a fresh invocation.
    """
    semaphore = asyncio.Semaphore(rate_limit)
    if required_fn is None:
        def required_fn(item):
            return _required_budget(
                item, item["url"], timeout, feed_indexes, options=item.get("options"),
            )

    async def guarded(index, item):
        async with semaphore:
            if budget_deadline is not None:
                required = required_fn(item)
                if not _budget_allows(index, now_fn(), required, budget_deadline):
                    logger.info(
                        "batch_download_links deferred link={} url={} budget exhausted",
                        item.get("link_id"), item.get("url"),
                    )
                    return "deferred"
            return await _download_one(item, timeout=timeout, feed_indexes=feed_indexes)

    return await asyncio.gather(
        *(guarded(index, item) for index, item in enumerate(pending))
    )


def _self_invoke() -> bool:
    function_name = os.environ.get("AWS_LAMBDA_FUNCTION_NAME")
    if not function_name:
        return False
    try:
        import importlib
        boto = importlib.import_module("boto" + "3")
        client = boto.client("lambda")
        client.invoke(
            FunctionName=function_name,
            InvocationType="Event",
            Payload=json.dumps({"action": LOCK_NAME}),
        )
        logger.info("batch_download_links self-invoked for continuation")
        return True
    except Exception as e:
        logger.warning("batch_download_links self-invoke failed: {}", e)
        return False


async def handle_batch_download_links() -> dict:
    token = pipeline_lock_service.acquire_exclusive_lock(
        LOCK_NAME, ttl_seconds=LOCK_TTL_SECONDS,
    )
    if not token:
        logger.info("batch_download_links: lock held, skipping")
        return {"status": "skip", "action": LOCK_NAME, "reason": "lock held"}

    batch_size = int(os.environ.get("BATCH_DOWNLOAD_SIZE", DEFAULT_BATCH_SIZE))
    rate_limit = int(os.environ.get("CRAWLER_RATE_LIMIT", DEFAULT_RATE_LIMIT))
    timeout = int(os.environ.get("CRAWLER_TIMEOUT", DEFAULT_DOWNLOAD_TIMEOUT))
    budget = int(os.environ.get("BATCH_DOWNLOAD_BUDGET_SECONDS", DEFAULT_BATCH_BUDGET))
    deadline = time.monotonic() + budget

    try:
        stale_recovered = link_download_service.recover_stale_tasks()
        if stale_recovered:
            logger.info(
                "batch_download_links recovered {} stale downloading task(s)",
                stale_recovered,
            )
        pending = link_download_service.list_queued_tasks(batch_size)
        logger.info(
            "batch_download_links: picked {} (batch={}, rate_limit={}, budget={}s)",
            len(pending), batch_size, rate_limit, budget,
        )
        if pending:
            feed_indexes = await _load_feed_indexes(pending)
            results = await run_batch_items(
                pending,
                rate_limit=rate_limit,
                timeout=timeout,
                feed_indexes=feed_indexes,
                budget_deadline=deadline,
            )
        else:
            results = []
        has_queued = link_download_service.has_queued_tasks()
    finally:
        pipeline_lock_service.release_lock_owned(LOCK_NAME, token)

    success = sum(1 for r in results if r == "success")
    deferred = sum(1 for r in results if r == "deferred")
    error = len(results) - success - deferred
    logger.info(
        "batch_download_links: success={} error={} deferred={} has_queued={}",
        success, error, deferred, has_queued,
    )

    continued = False
    if _needs_continuation(deferred, len(pending), batch_size, has_queued):
        continued = _self_invoke()

    return {
        "status": "ok",
        "action": LOCK_NAME,
        "picked": len(pending),
        "success": success,
        "error": error,
        "deferred": deferred,
        "continued": continued,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
