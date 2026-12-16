"""In-process link source fetchers for the worker Lambda.

Moved out of the CLI so link downloads run inside Worker Lambda without SSH to
the default EC2 node. Per-source modules keep parsing pure/testable.
"""

import asyncio
import os

import httpx

from storage.service import bot_config as bot_config_service

from .bilibili import fetch_bilibili_for_user
from .page import fetch_page
from .twitter import fetch_twitter
from .weixin import fetch_weixin
from .youtube import fetch_youtube


def detect_source(url: str) -> str:
    if 'mp.weixin.qq.com' in url:
        return 'weixin'
    if 'bilibili.com' in url:
        return 'bilibili'
    if 'youtube.com' in url or 'youtu.be' in url:
        return 'youtube'
    if 'x.com' in url or 'twitter.com' in url:
        return 'twitter'
    return 'page'


def pipeline_captions_enabled() -> bool:
    """Batch YouTube caption grant: off unless `RSS_YOUTUBE_CAPTIONS` is truthy."""
    return (os.environ.get("RSS_YOUTUBE_CAPTIONS") or "").strip().lower() in ("1", "true", "yes", "on")


def normalize_options(options: dict | None) -> dict:
    data = options if isinstance(options, dict) else {}
    page = data.get("page")
    try:
        page = int(page) if page is not None else 1
    except (TypeError, ValueError):
        page = 1
    lang = data.get("lang")
    lang = str(lang).strip() if isinstance(lang, str) and lang.strip() else "auto"
    captions_value = data.get("captions")
    captions = pipeline_captions_enabled() if captions_value is None else bool(captions_value)
    return {
        "page": page,
        "lang": lang,
        "captions": captions,
        "refresh": bool(data.get("refresh", False)),
    }


def extract_title(md: str) -> str:
    for line in md.splitlines():
        line = line.strip()
        if line.startswith('# '):
            return line[2:].strip()
        if line:
            break
    return ''


async def fetch_url(user_id: int, url: str, *, options: dict | None = None) -> tuple[str, str]:
    """Fetch one URL in-process; return `(markdown, method_used)`."""
    source = detect_source(url)
    opts = normalize_options(options)
    if source == 'youtube':
        return await asyncio.to_thread(fetch_youtube, url, opts['lang'], opts['captions']), source
    if source == 'twitter':
        bot_config = bot_config_service.get_config(user_id, "grok-x")
        if bot_config is None:
            raise Exception("grok-x bot is not configured for this owner")
        return await fetch_twitter(url, bot_config), source
    async with httpx.AsyncClient() as client:
        if source == 'weixin':
            return await fetch_weixin(client, url), source
        if source == 'bilibili':
            return await fetch_bilibili_for_user(user_id, client, url, page=opts['page']), source
        return await fetch_page(client, url), source
