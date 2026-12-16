"""Bilibili API fetcher using owner-shared cookies from the Mac watcher channel."""

import asyncio
import re
from urllib.parse import urlparse

import httpx

from storage.service.link_cookie import (
    BilibiliAuthError,
    invalidate_bilibili_cookie_cache,
    resolve_bilibili_cookies,
    validate_bilibili_cookies,
)

from .oxylabs import fetch_json

XOR_CODE = 23442827791579
MASK_CODE = 2251799813685247
BASE = 58
TABLE = 'FcwAPNKTMug3GV5Lj7EJnHpWsx4tb8haYeviqBz6rkCy12mUSDQX9RdoZf'
TR = {char: i for i, char in enumerate(TABLE)}

BILIBILI_REQUEST_TIMEOUT = 90


def bv2av(x: str) -> int:
    """Convert BV ID to AV number."""
    if not (x.startswith('BV1') or x.startswith('bv1')):
        raise ValueError('BV id must start with BV1')

    chars = list(x)
    chars[3], chars[9] = chars[9], chars[3]
    chars[4], chars[7] = chars[7], chars[4]

    aid = 0
    for i in range(3, 12):
        aid = aid * BASE + TR[chars[i]]

    return (aid & MASK_CODE) ^ XOR_CODE


def extract_bvid(url: str) -> str:
    match = re.search(r'/video/(BV[a-zA-Z0-9]+)', urlparse(url).path)
    if not match:
        raise ValueError(f"Could not extract BVID from URL: {url}")
    return match.group(1)


async def _bilibili_api_json(client: httpx.AsyncClient, url: str, cookies=None) -> dict:
    try:
        return await fetch_json(client, url, cookies, timeout=BILIBILI_REQUEST_TIMEOUT)
    except httpx.HTTPStatusError as exc:
        response = getattr(exc, 'response', None)
        status = response.status_code if response is not None else None
        if cookies and status in (400, 401, 403, 412):
            raise BilibiliAuthError(
                f"Bilibili login cookie invalid or expired (HTTP {status}); "
                "confirm Chrome on the Mac is signed in to Bilibili and retry",
            ) from exc
        raise Exception(f"Bilibili request failed with HTTP {status}") from exc


def _check_bilibili_code(data: dict, label: str, *, cookie_auth: bool = False) -> None:
    code = data.get('code')
    if code == -101:
        message = (
            "Bilibili login cookie invalid or expired (API code -101); "
            "confirm Chrome on the Mac is signed in to Bilibili and retry"
        )
        if cookie_auth:
            raise BilibiliAuthError(message)
        raise Exception(message)
    if code != 0:
        raise Exception(f"{label} API error: {data.get('message')}")


async def fetch_bilibili(
    client: httpx.AsyncClient,
    bvid: str,
    page: int = 1,
    cookies: list[dict] | None = None,
) -> str:
    if cookies is None:
        raise Exception("Bilibili cookies are required")
    cookies = validate_bilibili_cookies(cookies)
    aid = bv2av(bvid)

    info = await _bilibili_api_json(
        client, f"https://api.bilibili.com/x/web-interface/view?aid={aid}", cookies,
    )
    _check_bilibili_code(info, 'Bilibili', cookie_auth=True)

    pages = info['data']['pages']
    target = next((p for p in pages if p['page'] == page), None)
    if not target:
        raise Exception(f"Page {page} not found. Available: {', '.join(str(p['page']) for p in pages)}")

    cid = target['cid']
    title = info['data']['title']
    owner = info['data']['owner']['name']
    desc = info['data']['desc']
    part_title = target['part']

    sub_info = await _bilibili_api_json(
        client,
        f"https://api.bilibili.com/x/player/wbi/v2?aid={aid}&cid={cid}",
        cookies,
    )
    _check_bilibili_code(sub_info, 'Subtitle', cookie_auth=True)
    subtitles = sub_info.get('data', {}).get('subtitle', {}).get('subtitles', [])

    lines = [
        f"# {title}", "",
        f"- **BV**: {bvid}",
        f"- **UP**: {owner}",
        f"- **Link**: https://www.bilibili.com/video/{bvid}",
    ]
    if len(pages) > 1:
        lines.append(f"- **Page**: {page} - {part_title}")
    lines.append("")

    if desc and desc.strip():
        lines.extend(["## Description", "", desc, ""])

    if not subtitles:
        lines.extend(["## Subtitles", "", "*No subtitles available for this video*"])
    else:
        sub_url = f"https:{subtitles[0]['subtitle_url']}"
        sub_lang = subtitles[0]['lan_doc']
        sub_data = await _bilibili_api_json(client, sub_url)
        lines.extend([f"## Subtitles ({sub_lang})", ""])
        for item in sub_data.get('body') or []:
            lines.append(item['content'])

    return '\n'.join(lines)


async def fetch_bilibili_for_user(
    user_id: int,
    client: httpx.AsyncClient,
    url: str,
    page: int = 1,
) -> str:
    bvid = extract_bvid(url)
    resolution = await asyncio.to_thread(resolve_bilibili_cookies, user_id)
    try:
        return await fetch_bilibili(client, bvid, page, cookies=resolution.cookies)
    except BilibiliAuthError as auth_error:
        if resolution.source != 'cache':
            raise
        await asyncio.to_thread(invalidate_bilibili_cookie_cache, user_id)
        fresh = await asyncio.to_thread(resolve_bilibili_cookies, user_id, refresh=True)
        try:
            return await fetch_bilibili(client, bvid, page, cookies=fresh.cookies)
        except BilibiliAuthError:
            await asyncio.to_thread(invalidate_bilibili_cookie_cache, user_id)
            raise auth_error from None
