import re
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from storage.service import rss_feed as rss_feed_service

router = APIRouter(prefix="/rss-feed")

_ALLOWED_FEED_TYPES = {'rss', 'scrape', 'x'}

_X_HOSTS = {'x.com', 'twitter.com', 'mobile.twitter.com'}
_X_RESERVED_HANDLES = {
    "i", "home", "explore", "search", "settings", "notifications", "messages",
    "compose", "intent", "share", "hashtag", "login", "signup",
}


def _get_user_id(request: Request) -> int:
    return request.state.user_id


def _validate_feed_type(feed_type: Optional[str]) -> Optional[str]:
    if feed_type is None:
        return None
    if feed_type not in _ALLOWED_FEED_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"feed_type must be one of {sorted(_ALLOWED_FEED_TYPES)}",
        )
    return feed_type


def _validate_x_url(url: str) -> None:
    """Require an X/Twitter profile URL; posts, lists and other paths are rejected."""
    candidate = url.strip()
    if "://" not in candidate:
        candidate = f"https://{candidate}"
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        parsed = None
    host = (parsed.hostname or "").lower() if parsed else ""
    if host.startswith("www."):
        host = host[4:]
    segments = [segment for segment in parsed.path.split("/") if segment] if parsed else []
    handle = segments[0] if segments else ""
    valid = (
        host in _X_HOSTS
        and bool(segments)
        and not (len(segments) > 1 and segments[1].lower() in ("status", "statuses"))
        and handle.lower() not in _X_RESERVED_HANDLES
        and re.fullmatch(r"[A-Za-z0-9_]{1,15}", handle) is not None
    )
    if not valid:
        raise HTTPException(
            status_code=400,
            detail="feed_type='x' requires an X profile URL such as https://x.com/<handle>",
        )


def _validate_scrape_config(
    feed_type: Optional[str],
    scrape_config: Optional[Dict[str, Any]],
) -> None:
    if feed_type != 'scrape':
        return
    if not scrape_config or not isinstance(scrape_config, dict):
        raise HTTPException(
            status_code=400,
            detail="scrape_config is required when feed_type='scrape'",
        )
    item_selector = scrape_config.get('item_selector')
    if not isinstance(item_selector, str) or not item_selector.strip():
        raise HTTPException(
            status_code=400,
            detail="scrape_config.item_selector is required and must be a non-empty string",
        )
    date_format = scrape_config.get('date_format')
    date_selector = scrape_config.get('date_selector')
    if (
        isinstance(date_format, str)
        and date_format.strip()
        and not (isinstance(date_selector, str) and date_selector.strip())
    ):
        raise HTTPException(
            status_code=400,
            detail="scrape_config.date_format requires date_selector",
        )
    if (
        'resolve_wechat_original' in scrape_config
        and not isinstance(scrape_config.get('resolve_wechat_original'), bool)
    ):
        raise HTTPException(
            status_code=400,
            detail="scrape_config.resolve_wechat_original must be a boolean",
        )


class CreateFeedRequest(BaseModel):
    url: str
    title: Optional[str] = None
    feed_type: Optional[str] = None
    scrape_config: Optional[Dict[str, Any]] = None


class UpdateFeedRequest(BaseModel):
    rss_feed_id: str
    title: Optional[str] = None
    feed_type: Optional[str] = None
    scrape_config: Optional[Dict[str, Any]] = None


class FeedIdRequest(BaseModel):
    rss_feed_id: str


@router.get("/list")
async def list_feeds(
    request: Request,
    tag: Optional[str] = Query(None),
    on: Optional[str] = Query(None),
    from_: Optional[str] = Query(None, alias="from"),
    to: Optional[str] = Query(None),
    created_on: Optional[str] = Query(None),
    created_from: Optional[str] = Query(None),
    created_to: Optional[str] = Query(None),
    updated_on: Optional[str] = Query(None),
    updated_from: Optional[str] = Query(None),
    updated_to: Optional[str] = Query(None),
):
    user_id = _get_user_id(request)
    feeds = rss_feed_service.list_feeds(
        user_id,
        on=on, from_=from_, to=to,
        created_on=created_on, created_from=created_from, created_to=created_to,
        updated_on=updated_on, updated_from=updated_from, updated_to=updated_to,
        tag=tag,
    )
    return [f.to_dict() for f in feeds]


@router.post("")
async def create_feed(req: CreateFeedRequest, request: Request):
    user_id = _get_user_id(request)
    url = req.url.strip()
    if not url:
        raise HTTPException(status_code=400, detail="url is required")
    feed_type = _validate_feed_type(req.feed_type) or 'rss'
    if feed_type == 'x':
        _validate_x_url(url)
    _validate_scrape_config(feed_type, req.scrape_config)
    feed = rss_feed_service.add_feed(
        user_id,
        url,
        title=req.title,
        feed_type=feed_type,
        scrape_config=req.scrape_config,
    )
    return feed.to_dict()


@router.post("/update")
async def update_feed(req: UpdateFeedRequest, request: Request):
    user_id = _get_user_id(request)
    fields = {k: v for k, v in req.model_dump(exclude={"rss_feed_id"}).items() if v is not None}
    if not fields:
        raise HTTPException(status_code=400, detail="No fields to update")
    feed_type = _validate_feed_type(req.feed_type)
    if feed_type is not None or req.scrape_config is not None:
        existing = rss_feed_service.get_feed(user_id, req.rss_feed_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Feed not found")
        effective_type = feed_type or existing.feed_type or 'rss'
        if effective_type == 'x':
            _validate_x_url(existing.url)
        effective_config = req.scrape_config if req.scrape_config is not None else existing.scrape_config
        _validate_scrape_config(effective_type, effective_config)
    feed = rss_feed_service.update_feed(user_id, req.rss_feed_id, **fields)
    if not feed:
        raise HTTPException(status_code=404, detail="Feed not found")
    return feed.to_dict()


@router.post("/delete")
async def delete_feed(req: FeedIdRequest, request: Request):
    user_id = _get_user_id(request)
    ok = rss_feed_service.delete_feed(user_id, req.rss_feed_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Feed not found")
    return {"ok": True}


@router.post("/restore")
async def restore_feed(req: FeedIdRequest, request: Request):
    user_id = _get_user_id(request)
    ok = rss_feed_service.restore_feed(user_id, req.rss_feed_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Feed not found or not deleted")
    return {"ok": True}


@router.get("/deleted")
async def list_deleted_feeds(request: Request, limit: int = 50):
    user_id = _get_user_id(request)
    feeds = rss_feed_service.list_deleted_feeds(user_id, limit=limit)
    return [f.to_dict() for f in feeds]
