import asyncio
import os
import time
from pathlib import Path
from typing import List, Literal, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from agent.vm_command import run_vm_command as _exec
from api.controller.inline import INLINE_BOT_NAME
from storage.service import bot_config as bot_service
from storage.service import link as link_service
from storage.service import link_content as link_content_service
from storage.service import link_cookie as link_cookie_service
from storage.service import link_digest as link_digest_service
from storage.service import link_download as link_download_service
from storage.service.time_range import describe_time_range


router = APIRouter(prefix="/link")


def _get_user_id(request: Request) -> int:
    return request.state.user_id


class CreateLinkRequest(BaseModel):
    url: str
    title: Optional[str] = None
    timestamp: Optional[int] = None


class VisitLinkRequest(BaseModel):
    url: str
    title: Optional[str] = None


class BatchCreateLinksRequest(BaseModel):
    links: List[CreateLinkRequest]


class DownloadLinksRequest(BaseModel):
    urls: List[str]


class FetchLinkRequest(BaseModel):
    url: str
    page: int = 1
    lang: str = "auto"
    captions: bool = True
    refresh: bool = False
    link_id: Optional[str] = None
    activity_id: Optional[str] = None


class CookieResultRequest(BaseModel):
    version: Optional[int] = None
    request_id: Optional[str] = None
    status: str
    provider: Optional[str] = None
    cookies: Optional[List[dict]] = None
    error_code: Optional[str] = None
    earliest_expiry_unix: Optional[float] = None


class CreatePageLinkRequest(BaseModel):
    path: str
    title: Optional[str] = None
    content: Optional[str] = None


class LinkContentMetaRequest(BaseModel):
    url: Optional[str] = None
    link_id: Optional[str] = None
    activity_id: Optional[str] = None
    content_key: Optional[str] = None
    content: Optional[str] = None
    summary_content_key: Optional[str] = None
    title: Optional[str] = None
    download_status: Optional[str] = None
    force: bool = False


class TldrRequest(BaseModel):
    link_id: Optional[str] = None
    activity_id: Optional[str] = None
    force: bool = False


class DigestGenerateRequest(BaseModel):
    date: Optional[str] = None
    notify: bool = False


class ActivityIdRequest(BaseModel):
    activity_id: str


TLDR_MAX_TOKENS = 2000
TLDR_TIMEOUT = 60.0
TLDR_SYSTEM_PROMPT = (
    "You summarize saved web content for personal knowledge management. "
    "Return concise Markdown with the main points, key details, and any useful caveats. "
    "Do not include preambles."
)
Y_AGENT_HOME = Path(os.environ.get("Y_AGENT_HOME") or "/Users/roy/luohy15").expanduser().resolve()


def _safe_link_key(content_key: str) -> str:
    if not content_key or content_key.startswith(("/", "~")) or ".." in content_key.split("/"):
        raise HTTPException(status_code=400, detail="Invalid content key")
    return content_key


def _vm_content_path(content_key: str) -> str:
    key = _safe_link_key(content_key)
    path = (Y_AGENT_HOME / key).resolve()
    if path != Y_AGENT_HOME and Y_AGENT_HOME not in path.parents:
        raise HTTPException(status_code=400, detail="Invalid content key")
    return str(path)


async def _read_vm_content(user_id: int, content_key: Optional[str]) -> Optional[str]:
    if not content_key:
        return None
    path = _vm_content_path(content_key)
    try:
        return await _exec(user_id, ["bash", "-lc", "cat \"$1\"", "_", path], timeout=30, work_dir=None)
    except Exception:
        return None


def _is_s3_link_key(content_key: Optional[str]) -> bool:
    """Legacy lifelog/link/ keys and per-tenant lifelog/<user>/link/ keys are S3 objects."""
    return link_content_service.is_s3_link_key(content_key)


async def _read_link_content(user_id: int, content_key: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """Return (text, status). status is "missing" only for an absent S3 object."""
    if not content_key:
        return None, None
    if not _is_s3_link_key(content_key):
        return await _read_vm_content(user_id, content_key), None
    try:
        text = await asyncio.to_thread(link_content_service.read_s3_text, content_key)
    except link_content_service.LinkObjectMissing:
        return None, "missing"
    except link_content_service.LinkObjectUnavailable as exc:
        raise HTTPException(status_code=503, detail="Link content is temporarily unavailable") from exc
    return text, None


async def _put_link_object(key: str, content: str) -> None:
    try:
        await asyncio.to_thread(link_content_service.put_link_object, key, content)
    except link_content_service.LinkContentInvalidKey as exc:
        raise HTTPException(status_code=400, detail="Invalid content key") from exc
    except link_content_service.LinkContentTooLarge as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except link_content_service.LinkContentUnavailable as exc:
        raise HTTPException(status_code=503, detail="Link content storage is temporarily unavailable") from exc


def _s3_uri(key: str) -> str:
    return link_content_service.s3_uri(key)


def _link_meta(obj) -> dict:
    return link_content_service.link_meta(obj)


def _reused_payload(meta: dict) -> dict:
    return link_content_service.reused_payload(meta)


def _existing_content_meta(
    user_id: int,
    link_id: Optional[str],
    activity_id: Optional[str],
    url: Optional[str],
) -> Optional[dict]:
    """Existing content that the overwrite guard protects, if any."""
    return link_content_service.existing_content_meta(user_id, link_id, activity_id, url)


def _resolve_link_time(
    time: Optional[str], tz: Optional[str],
) -> tuple[Optional[str], Optional[str], Optional[dict]]:
    if time is None:
        return None, None, None
    time_range = describe_time_range(time, tz=tz)
    if not time_range["recognized"]:
        return None, None, time_range
    return time_range["from_date"], time_range["to_date"], time_range


@router.get("/list")
def list_links(
    request: Request,
    query: Optional[str] = Query(None),
    limit: Optional[int] = Query(None),
    offset: Optional[int] = Query(None),
    page: Optional[int] = Query(None),
    page_size: Optional[int] = Query(None),
    order: Literal["asc", "desc"] = Query("desc"),
    todo_id: Optional[str] = Query(None),
    entity_id: Optional[str] = Query(None),
    downloaded: Optional[bool] = Query(None),
    download_status: Optional[Literal["done", "failed", "pending", "not_downloaded"]] = Query(None),
    source_feed_id: Optional[str] = Query(None),
    source: Optional[str] = Query(None),
    tag: Optional[str] = Query(None),
    on: Optional[str] = Query(None),
    from_: Optional[str] = Query(None, alias="from"),
    to: Optional[str] = Query(None),
    time: Optional[str] = Query(None),
    created_on: Optional[str] = Query(None),
    created_from: Optional[str] = Query(None),
    created_to: Optional[str] = Query(None),
    updated_on: Optional[str] = Query(None),
    updated_from: Optional[str] = Query(None),
    updated_to: Optional[str] = Query(None),
    tz: Optional[str] = Query(None),
):
    user_id = _get_user_id(request)
    if time is not None and (on is not None or from_ is not None or to is not None):
        raise HTTPException(status_code=422, detail="time cannot be combined with on/from/to")
    time_range = None
    if time is not None:
        from_, to, time_range = _resolve_link_time(time, tz)
    legacy = page is None and page_size is None and (limit is not None or offset is not None)
    if not legacy and (page is not None or page_size is not None) and (limit is not None or offset is not None):
        raise HTTPException(status_code=422, detail="page/page_size cannot be combined with limit/offset")
    page_value = page if page is not None else 1
    page_size_value = page_size if page_size is not None else 50
    if not legacy and (page_value < 1 or page_size_value < 1 or page_size_value > 200):
        raise HTTPException(status_code=422, detail="page must be >= 1 and page_size between 1 and 200")

    activity_ids = None
    if todo_id:
        from storage.service.link_todo_relation import list_by_todo
        activity_ids = list_by_todo(user_id, todo_id)
    elif entity_id:
        from storage.repository.entity_link_relation import list_by_entity
        activity_ids = list_by_entity(user_id, entity_id)

    if legacy:
        if activity_ids is not None and not activity_ids:
            return []
        links = link_service.list_links(
            user_id, query=query,
            limit=limit if limit is not None else 50,
            offset=offset if offset is not None else 0,
            activity_ids=activity_ids,
            order=order,
            downloaded=downloaded,
            download_status=download_status,
            source_feed_id=source_feed_id,
            source=source,
            tag=tag,
            on=on, from_=from_, to=to,
            created_on=created_on, created_from=created_from, created_to=created_to,
            updated_on=updated_on, updated_from=updated_from, updated_to=updated_to,
            tz=tz,
        )
        return [link.to_dict() for link in links]

    if activity_ids is not None and not activity_ids:
        payload = {
            "total": 0,
            "page": page_value,
            "page_size": page_size_value,
            "total_pages": 0,
            "items": [],
        }
        if time is not None:
            payload["time_range"] = time_range
        return payload
    envelope = link_service.list_links_page(
        user_id, query=query,
        page=page_value, page_size=page_size_value,
        activity_ids=activity_ids,
        order=order,
        downloaded=downloaded,
        download_status=download_status,
        source_feed_id=source_feed_id,
        source=source,
        tag=tag,
        on=on, from_=from_, to=to,
        created_on=created_on, created_from=created_from, created_to=created_to,
        updated_on=updated_on, updated_from=updated_from, updated_to=updated_to,
        tz=tz,
    )
    payload = {
        "total": envelope["total"],
        "page": envelope["page"],
        "page_size": envelope["page_size"],
        "total_pages": envelope["total_pages"],
        "items": [link.to_dict() for link in envelope["items"]],
    }
    if time is not None:
        payload["time_range"] = time_range
    return payload


@router.get("/analytics")
def link_analytics(
    request: Request,
    from_: Optional[str] = Query(None, alias="from"),
    to: Optional[str] = Query(None),
    tz: Optional[str] = Query(None),
    source: Optional[str] = Query(None),
):
    user_id = _get_user_id(request)
    try:
        return link_service.get_link_analytics(
            user_id, from_=from_, to=to, tz=tz, source=source,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _validate_digest_date(value: str) -> str:
    try:
        link_digest_service.parse_report_date(value)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="date must be YYYY-MM-DD") from exc
    return value


@router.get("/digest/days")
async def list_link_digest_days(request: Request):
    user_id = _get_user_id(request)
    try:
        days = await asyncio.to_thread(link_digest_service.list_digest_days, user_id)
    except (link_content_service.LinkObjectUnavailable, link_content_service.LinkContentError) as exc:
        raise HTTPException(status_code=503, detail="Link content is temporarily unavailable") from exc
    return {"days": days}


@router.get("/digest")
async def get_link_digest(request: Request, date: Optional[str] = Query(None)):
    user_id = _get_user_id(request)
    if date is not None:
        date = _validate_digest_date(date)
        try:
            markdown = await asyncio.to_thread(
                link_digest_service.get_digest_markdown, user_id, date,
            )
        except (link_content_service.LinkObjectUnavailable, link_content_service.LinkContentError) as exc:
            raise HTTPException(status_code=503, detail="Link content is temporarily unavailable") from exc
        if markdown is None:
            raise HTTPException(status_code=404, detail="Digest not found")
        return {"date": date, "markdown": markdown}
    try:
        days = await asyncio.to_thread(link_digest_service.list_digest_days, user_id)
    except (link_content_service.LinkObjectUnavailable, link_content_service.LinkContentError) as exc:
        raise HTTPException(status_code=503, detail="Link content is temporarily unavailable") from exc
    if not days:
        return {"date": None, "markdown": None}
    latest = days[0]
    try:
        markdown = await asyncio.to_thread(
            link_digest_service.get_digest_markdown, user_id, latest,
        )
    except (link_content_service.LinkObjectUnavailable, link_content_service.LinkContentError) as exc:
        raise HTTPException(status_code=503, detail="Link content is temporarily unavailable") from exc
    if markdown is None:
        return {"date": None, "markdown": None}
    return {"date": latest, "markdown": markdown}


@router.post("/digest/generate", status_code=202)
async def generate_link_digest(req: DigestGenerateRequest, request: Request):
    user_id = _get_user_id(request)
    date_value = _validate_digest_date(req.date) if req.date else None
    try:
        await asyncio.to_thread(
            link_digest_service.trigger_generate_link_digest,
            user_id, date_value, bool(req.notify),
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Could not queue digest generation") from exc
    return {"status": "queued"}


@router.post("")
def create_link(req: CreateLinkRequest, request: Request):
    user_id = _get_user_id(request)
    link = link_service.add_link(user_id, req.url, title=req.title, timestamp=req.timestamp)
    return link.to_dict()


@router.post("/visit")
def visit_link(req: VisitLinkRequest, request: Request):
    """Record an interactive `y link fetch` visit (third visit channel, source='fetch')."""
    user_id = _get_user_id(request)
    import time
    link = link_service.add_link_fetch(user_id, req.url, req.title, int(time.time() * 1000))
    return {"link_id": link.link_id, "activity_id": link.activity_id, "base_url": link.base_url}


@router.post("/batch")
def batch_create_links(req: BatchCreateLinksRequest, request: Request):
    user_id = _get_user_id(request)
    count = link_service.add_links_batch(user_id, [link.model_dump() for link in req.links])
    return {"count": count}


@router.post("/download")
def download_links(req: DownloadLinksRequest, request: Request):
    user_id = _get_user_id(request)
    results = link_service.request_downloads(req.urls, user_id)
    if any(item['download_status'] == 'pending' for item in results):
        link_service.trigger_batch_download()
    return results


def _normalize_fetch_url(value: str) -> str:
    value = (value or "").strip()
    if value.startswith(("http://", "https://")):
        return value
    return "https://" + value


def _done_fetch_payload(title, link_id, content_key, *, reused: bool = False) -> dict:
    s3_uri = link_content_service.s3_uri(content_key) if (
        content_key and link_content_service.is_s3_link_key(content_key)
    ) else None
    return {
        "status": "done",
        "title": title,
        "link_id": link_id,
        "content_key": content_key,
        "s3_uri": s3_uri,
        "path": s3_uri,
        "reused": reused,
        "error": None,
        "error_code": None,
    }


@router.post("/fetch")
def fetch_link(req: FetchLinkRequest, request: Request):
    """Create/reuse a link task for an interactive `y link fetch` request."""
    user_id = _get_user_id(request)
    url = _normalize_fetch_url(req.url)
    if not url or url == "https://":
        raise HTTPException(status_code=422, detail="url required")
    if req.page < 1:
        raise HTTPException(status_code=422, detail="page must be >= 1")
    lang = (req.lang or "").strip()
    if not lang or len(lang) > 64:
        raise HTTPException(status_code=422, detail="lang must be a short nonempty code")
    if req.link_id and link_service.get_link_by_id(req.link_id, user_id=user_id) is None:
        raise HTTPException(status_code=404, detail="Link not found")
    if req.activity_id:
        activity = link_service.get_link(user_id, req.activity_id)
        if activity is None or (req.link_id and activity.link_id != req.link_id):
            raise HTTPException(status_code=404, detail="Activity not found")
    video_id = link_service.extract_youtube_video_id(url)
    is_youtube = video_id is not None
    if is_youtube:
        url = link_service.canonical_youtube_url(url)
    options = {
        "page": req.page,
        "lang": lang,
        "captions": req.captions,
        "refresh": req.refresh,
    }

    existing = link_service.find_youtube_link(user_id, video_id) if is_youtube else None
    if existing and existing.get("content_key") and not req.refresh:
        target_link_id = existing.get("link_id")
        if req.link_id or req.activity_id:
            target_link_id = req.link_id or existing.get("link_id")
            link_service.update_download_status(
                target_link_id, "done", content_key=existing.get("content_key"),
                url=url, activity_id=req.activity_id, user_id=user_id,
            )
        return _done_fetch_payload(
            existing.get("title"), target_link_id, existing.get("content_key"), reused=True,
        )

    if req.link_id:
        target_link_id = req.link_id
        target_activity_id = req.activity_id
        fetch_url = url
        title = existing.get("title") if existing else None
    elif existing:
        target_link_id = existing["link_id"]
        target_activity_id = existing.get("activity_id")
        fetch_url = existing.get("url") or url
        title = existing.get("title")
    else:
        visit = link_service.add_link_fetch(user_id, url, None, int(time.time() * 1000))
        target_link_id = visit.link_id
        target_activity_id = visit.activity_id if url != visit.base_url else None
        fetch_url = url
        title = None

    if not req.refresh:
        current = link_content_service.existing_content_meta(
            user_id, target_link_id, target_activity_id, fetch_url,
        )
        if current:
            link_service.update_download_status(
                target_link_id, "done", content_key=current.get("content_key"),
                url=fetch_url, activity_id=target_activity_id, user_id=user_id,
            )
            return _done_fetch_payload(
                current.get("title") or title,
                target_link_id,
                current.get("content_key"),
                reused=True,
            )

    if not link_service.mark_download_pending(
        target_link_id, activity_id=target_activity_id, user_id=user_id,
    ):
        raise HTTPException(status_code=404, detail="Link not found")
    task = link_download_service.enqueue_fetch_task(
        user_id,
        link_id=target_link_id,
        activity_id=target_activity_id,
        url=fetch_url,
        title=title,
        options=options,
    )
    link_service.trigger_batch_download()
    return task


@router.get("/download/tasks")
def list_download_tasks(
    request: Request,
    status: Optional[str] = Query(None),
    page: int = Query(1),
    page_size: int = Query(25),
):
    user_id = _get_user_id(request)
    try:
        return link_download_service.list_tasks(
            user_id, status=status, page=page, page_size=page_size,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/download/tasks/{task_id}")
def get_download_task(task_id: str, request: Request):
    user_id = _get_user_id(request)
    task = link_download_service.get_task(user_id, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Download task not found")
    content_key = task.get("content_key")
    if content_key and link_content_service.is_s3_link_key(content_key):
        task["s3_uri"] = link_content_service.s3_uri(content_key)
        task["path"] = task["s3_uri"]
    return task


@router.get("/cookies/pending")
def poll_cookie_request(request: Request):
    user_id = _get_user_id(request)
    return {"request": link_cookie_service.poll_pending_request(user_id)}


@router.post("/cookies/requests/{request_id}/result")
def submit_cookie_request_result(
    request_id: str, req: CookieResultRequest, request: Request,
):
    user_id = _get_user_id(request)
    try:
        return link_cookie_service.submit_cookie_result(user_id, request_id, req.model_dump())
    except link_cookie_service.CookieRequestNotFound as exc:
        raise HTTPException(status_code=404, detail="Cookie request not found") from exc
    except link_cookie_service.CookieRequestInvalid as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/download/tasks/clear")
def clear_download_tasks(request: Request):
    user_id = _get_user_id(request)
    return {"deleted": link_download_service.clear_finished_tasks(user_id)}


@router.post("/download/tasks/{task_id}/cancel")
def cancel_download_task(task_id: str, request: Request):
    user_id = _get_user_id(request)
    try:
        return link_download_service.cancel_task(user_id, task_id)
    except link_download_service.TaskNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Download task not found") from exc
    except link_download_service.TaskStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/download/tasks/{task_id}/retry")
def retry_download_task(task_id: str, request: Request):
    user_id = _get_user_id(request)
    try:
        task = link_download_service.retry_task(user_id, task_id)
    except link_download_service.TaskNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Download task not found") from exc
    except link_download_service.TaskStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    link_service.trigger_batch_download()
    return task


@router.post("/from-page")
async def create_page_link(req: CreatePageLinkRequest, request: Request):
    user_id = _get_user_id(request)
    import time
    url = f"page://{req.path}"
    title = req.title or req.path.rsplit("/", 1)[-1].removesuffix(".md")
    timestamp = int(time.time() * 1000)
    link = await asyncio.to_thread(
        link_service.add_link, user_id, url, title=title, timestamp=timestamp,
    )
    if req.content:
        content_key = await asyncio.to_thread(
            link_service.build_content_key, link.link_id, user_id=user_id,
        )
        await _put_link_object(content_key, req.content)
        await asyncio.to_thread(
            link_service.update_download_status,
            link.link_id, "done", content_key=content_key, user_id=user_id,
        )
    else:
        await asyncio.to_thread(
            link_service.update_download_status,
            link.link_id, "done", content_key=req.path, user_id=user_id,
        )
    updated = await asyncio.to_thread(link_service.get_link, user_id, link.activity_id)
    return updated.to_dict()


@router.post("/content-meta")
def save_link_content_meta(req: LinkContentMetaRequest, request: Request):
    user_id = _get_user_id(request)
    try:
        return link_content_service.save_content_meta(
            user_id,
            url=req.url,
            link_id=req.link_id,
            activity_id=req.activity_id,
            content_key=req.content_key,
            content=req.content,
            summary_content_key=req.summary_content_key,
            title=req.title,
            download_status=req.download_status,
            force=req.force,
        )
    except link_content_service.LinkContentInvalidKey as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except link_content_service.LinkContentTooLarge as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except link_content_service.LinkContentUnavailable as exc:
        raise HTTPException(status_code=503, detail="Link content storage is temporarily unavailable") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/tldr")
async def generate_link_tldr(req: TldrRequest, request: Request):
    user_id = _get_user_id(request)
    if bool(req.link_id) == bool(req.activity_id):
        raise HTTPException(status_code=400, detail="Exactly one of link_id or activity_id required")

    link = (
        await asyncio.to_thread(link_service.get_link, user_id, req.activity_id)
        if req.activity_id
        else await asyncio.to_thread(link_service.get_link_by_id, req.link_id or "")
    )
    if not link:
        raise HTTPException(status_code=404, detail="Link not found")

    result = link.to_dict() if hasattr(link, "to_dict") else {
        "link_id": link.link_id,
        "base_url": link.base_url,
        "title": link.title,
        "download_status": link.download_status,
        "content_key": link.content_key,
        "summary_content_key": link.summary_content_key,
    }
    existing_key = result.get("summary_content_key")
    if existing_key and not req.force:
        return {
            "link_id": result.get("link_id"),
            "activity_id": req.activity_id,
            "summary_content_key": existing_key,
            "summary": (await _read_link_content(user_id, existing_key))[0],
            "skipped": True,
        }

    content_key = result.get("content_key")
    content, _content_status = await _read_link_content(user_id, content_key)
    if not content:
        raise HTTPException(status_code=400, detail="Link content is not available")

    summary = await _call_tldr_bot(user_id, content, result.get("title"), result.get("url") or result.get("base_url"))
    if req.activity_id:
        summary_key = link_service.build_summary_key(result["link_id"], req.activity_id, user_id=user_id)
        await _put_link_object(summary_key, summary)
        await asyncio.to_thread(
            link_service.update_summary_content_key, req.activity_id, summary_key, is_activity=True,
        )
    else:
        summary_key = link_service.build_summary_key(result["link_id"], user_id=user_id)
        await _put_link_object(summary_key, summary)
        await asyncio.to_thread(
            link_service.update_summary_content_key, result["link_id"], summary_key, is_activity=False,
        )
    return {
        "link_id": result.get("link_id"),
        "activity_id": req.activity_id,
        "summary_content_key": summary_key,
        "summary": summary,
        "skipped": False,
    }


@router.get("/content")
async def get_link_content(
    request: Request,
    activity_id: Optional[str] = Query(None),
    link_id: Optional[str] = Query(None),
):
    user_id = _get_user_id(request)
    if activity_id:
        link = await asyncio.to_thread(link_service.get_link, user_id, activity_id)
    elif link_id:
        link = await asyncio.to_thread(link_service.get_link_by_id, link_id)
    else:
        raise HTTPException(status_code=400, detail="activity_id or link_id required")
    if not link:
        raise HTTPException(status_code=404, detail="Link not found")

    result = link.to_dict() if hasattr(link, 'to_dict') else {
        "link_id": link.link_id,
        "base_url": link.base_url,
        "title": link.title,
        "download_status": link.download_status,
        "content_key": link.content_key,
        "summary_content_key": link.summary_content_key,
        "source": link.source,
        "source_feed_id": link.source_feed_id,
    }

    content, content_status = await _read_link_content(user_id, result.get("content_key"))
    summary, _summary_status = await _read_link_content(user_id, result.get("summary_content_key"))
    result["content"] = content
    result["summary"] = summary
    if content_status:
        result["content_status"] = content_status
    return result


@router.get("/resolve")
def resolve_url(request: Request, url: str = Query(...)):
    user_id = _get_user_id(request)
    if not url:
        raise HTTPException(status_code=400, detail="url required")
    return link_service.resolve_url(user_id, url)


@router.get("/resolve-youtube")
def resolve_youtube_link(request: Request, video_id: str = Query(...)):
    user_id = _get_user_id(request)
    if not video_id:
        raise HTTPException(status_code=400, detail="video_id required")
    found = link_service.find_youtube_link(user_id, video_id)
    if not found:
        return {"found": False}
    payload = _link_meta(found)
    payload["found"] = True
    key = payload.get("content_key")
    if key and _is_s3_link_key(key):
        payload["s3_uri"] = _s3_uri(key)
    return payload


async def _call_tldr_bot(user_id: int, content: str, title: Optional[str], url: Optional[str]) -> str:
    bot_config = bot_service.get_config(user_id, INLINE_BOT_NAME)
    if not bot_config or not bot_config.api_key or not bot_config.model:
        raise HTTPException(
            status_code=502,
            detail=f"Bot {INLINE_BOT_NAME!r} is not configured for this user (api_key and model required)",
        )

    user_content = "\n".join([
        f"Title: {title or ''}",
        f"URL: {url or ''}",
        "",
        "Content:",
        content,
    ])
    from agent.openai_chat import openai_chat_completion
    try:
        result, _ = await openai_chat_completion(
            [{"role": "user", "content": user_content}],
            bot_config,
            max_tokens=bot_config.max_tokens or TLDR_MAX_TOKENS,
            system_prompt=TLDR_SYSTEM_PROMPT,
            timeout=TLDR_TIMEOUT,
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"LLM request failed: {e}") from e
    return (result or "").strip()


@router.post("/delete")
def delete_link(req: ActivityIdRequest, request: Request):
    user_id = _get_user_id(request)
    success = link_service.delete_link(user_id, req.activity_id)
    if not success:
        raise HTTPException(status_code=404, detail="Link activity not found")
    return {"ok": True}
