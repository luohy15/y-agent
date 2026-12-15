"""BV/AV number conversion, Bilibili cookie validation, and Bilibili fetching."""

import json

import httpx

from ._oxylabs import fetch_json, load_cookies_from_chrome

XOR_CODE = 23442827791579
MASK_CODE = 2251799813685247
BASE = 58
TABLE = 'FcwAPNKTMug3GV5Lj7EJnHpWsx4tb8haYeviqBz6rkCy12mUSDQX9RdoZf'
TR = {char: i for i, char in enumerate(TABLE)}

BILIBILI_COOKIE_DOMAIN = '.bilibili.com'
BILIBILI_LOGIN_KEYS = ('SESSDATA', 'bili_jct', 'DedeUserID')
BILIBILI_COOKIE_MAX_BYTES = 7000
BILIBILI_COOKIE_HARD_LIMIT = 8192
BILIBILI_REQUEST_TIMEOUT = 90


class BilibiliCookieError(ValueError):
    """A readable Bilibili cookie failure with a stable machine code."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{message} ({code})")
        self.code = code


class BilibiliAuthError(Exception):
    """Bilibili rejected the supplied login cookie on an authenticated API."""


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


def filter_bilibili_cookies(cookies) -> list[dict]:
    """Keep only `.bilibili.com` entries and return Oxylabs `{key, value}` rows.

    Entries without a `domain` field are trusted because the stdin/Mac payloads
    already carry only that domain; Chrome results keep their domain attribute.
    """
    if not isinstance(cookies, (list, tuple)):
        return []
    filtered: list[dict] = []
    for item in cookies:
        if not isinstance(item, dict):
            continue
        domain = item.get('domain')
        if domain is not None and domain != BILIBILI_COOKIE_DOMAIN:
            continue
        key = item.get('key') if 'key' in item else item.get('name')
        value = item.get('value')
        if not isinstance(key, str) or not isinstance(value, str):
            continue
        if not key or not value:
            continue
        filtered.append({'key': key, 'value': value})
    return filtered


def validate_bilibili_cookies(cookies) -> list[dict]:
    """Filter, check login keys, and enforce the 7,000-byte precheck."""
    filtered = filter_bilibili_cookies(cookies)
    if not filtered:
        raise BilibiliCookieError(
            'cookie_missing',
            'No .bilibili.com cookies found; sign in to Bilibili in Chrome on the Mac',
        )
    names = {item['key'] for item in filtered}
    missing = [key for key in BILIBILI_LOGIN_KEYS if key not in names]
    if missing:
        raise BilibiliCookieError(
            'login_cookie_missing',
            f"Bilibili login cookie missing ({', '.join(missing)}); sign in to Bilibili in Chrome on the Mac",
        )
    size = len(json.dumps(filtered, ensure_ascii=False).encode('utf-8'))
    if size > BILIBILI_COOKIE_MAX_BYTES or size > BILIBILI_COOKIE_HARD_LIMIT:
        raise BilibiliCookieError(
            'cookie_too_large',
            f'Bilibili cookie payload too large for Oxylabs: {size} bytes exceeds '
            f'{BILIBILI_COOKIE_MAX_BYTES}-byte limit',
        )
    return filtered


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


async def _fetch_bilibili(
    client: httpx.AsyncClient,
    bvid: str,
    page: int = 1,
    cookies: list[dict] | None = None,
) -> str:
    if cookies is None:
        cookies = load_cookies_from_chrome(BILIBILI_COOKIE_DOMAIN)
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
