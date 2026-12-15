"""`y link fetch <url>` — fetch content from a URL and save as markdown.

Routes to per-source handlers based on URL host:
- mp.weixin.qq.com → Oxylabs + WeChat HTML parser
- bilibili.com    → Oxylabs + Bilibili API (Chrome cookies)
- youtube.com / youtu.be → Oxylabs youtube_subtitles captions
- x.com / twitter.com → Jina AI reader
- everything else → Oxylabs + generic HTML extractor

Content is uploaded through the API, which stores it at
`s3://<bucket>/lifelog/link/<link_id>/content.md`. No local content file is written.
"""

import asyncio
import json
import os
import re
from urllib.parse import urlparse

import click
import httpx
from dotenv import load_dotenv

from yagent.api_client import api_request

from ._bilibili import BilibiliAuthError, _fetch_bilibili
from ._cookie_cache import invalidate_bilibili_cookie_cache, resolve_bilibili_cookies
from ._oxylabs import fetch_raw
from ._resolve import normalize_url
from ._youtube import (
    CaptionError,
    canonical_video_url,
    extract_video_id,
    fetch_captions,
    parse_description,
)


CURRENT_LINK_ID: str | None = None
CURRENT_ACTIVITY_ID: str | None = None
LINK_CONTENT_MAX_BYTES = 5 * 1024 * 1024


def _upload_content(url: str, title: str | None, content: str, force: bool = False) -> dict:
    if len(content.encode("utf-8")) > LINK_CONTENT_MAX_BYTES:
        raise click.ClickException("Link content exceeds the 5 MB limit")
    resp = api_request("POST", "/api/link/content-meta", json={
        "url": url,
        "link_id": CURRENT_LINK_ID,
        "activity_id": CURRENT_ACTIVITY_ID,
        "content": content,
        "title": title,
        "download_status": "done",
        "force": force,
    })
    return resp.json()


def _done_payload(
    title: str | None,
    meta: dict,
    *,
    reused: bool = False,
    link_id: str | None = None,
) -> dict:
    s3_uri = meta.get("s3_uri")
    return {
        "status": "done",
        "title": title,
        "link_id": link_id or meta.get("link_id"),
        "content_key": meta.get("content_key"),
        "s3_uri": s3_uri,
        "path": s3_uri,
        "reused": reused,
        "error": None,
        "error_code": None,
    }


def _resolve_youtube_existing(video_id: str) -> dict | None:
    """Find an existing link/content for a YouTube video ID, or None."""
    resp = api_request("GET", "/api/link/resolve-youtube", params={"video_id": video_id})
    data = resp.json()
    if not data.get("found"):
        return None
    return data


def _record_reused_target(
    link_id: str | None,
    activity_id: str | None,
    content_key: str,
    url: str,
) -> None:
    """Mark an explicit pipeline target done with the reused content key."""
    api_request("POST", "/api/link/content-meta", json={
        "url": url,
        "link_id": link_id,
        "activity_id": activity_id,
        "content_key": content_key,
        "download_status": "done",
    })


def _error_payload(error: str) -> dict:
    from storage.service.link_download import normalize_download_error
    error_code, _detail = normalize_download_error(error)
    return {
        "status": "failed",
        "title": None,
        "path": None,
        "error": error,
        "error_code": error_code,
    }


def _cli_error(error: str, json_output: bool) -> None:
    if json_output:
        click.echo(json.dumps(_error_payload(error)))
        return
    raise click.ClickException(error)


def _parse_cookies_stdin(raw: str) -> list[dict]:
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ValueError("--cookies-stdin expects JSON cookie payload") from exc
    if isinstance(payload, dict):
        payload = payload.get("cookies")
    if not isinstance(payload, list):
        raise ValueError('--cookies-stdin expects a JSON array or {"cookies": [...]}')
    return payload


def _detect_source(url: str) -> str:
    if 'mp.weixin.qq.com' in url:
        return 'weixin'
    if 'bilibili.com' in url:
        return 'bilibili'
    if 'youtube.com' in url or 'youtu.be' in url:
        return 'youtube'
    if 'x.com' in url or 'twitter.com' in url:
        return 'twitter'
    if 'zhihu.com' in url:
        return 'zhihu'
    return 'page'


def _extract_weixin_id(url: str) -> str:
    path = urlparse(url).path
    if path.startswith('/s/'):
        return path[3:]
    if path.startswith('/s'):
        return path[2:]
    return path.split('/')[-1] or 'article'


def _extract_bvid(url: str) -> str:
    match = re.search(r'/video/(BV[a-zA-Z0-9]+)', urlparse(url).path)
    if not match:
        raise ValueError(f"Could not extract BVID from URL: {url}")
    return match.group(1)


def _extract_twitter_info(url: str) -> tuple[str, str]:
    match = re.search(r'/([^/]+)/status/(\d+)', urlparse(url).path)
    if not match:
        raise ValueError(f"Could not extract Twitter info from URL: {url}")
    return match.group(1), match.group(2)


# --- Twitter / X ---

async def _fetch_twitter(client: httpx.AsyncClient, url: str) -> str:
    username, status_id = _extract_twitter_info(url)
    normalized = f"https://x.com/{username}/status/{status_id}"

    resp = await client.get(f"https://r.jina.ai/{normalized}")
    if resp.status_code != 200:
        raise Exception(f"Jina fetch failed with status {resp.status_code}")
    content = resp.text

    md = '\n'.join([
        f"# Tweet by @{username}",
        "",
        f"- **User**: @{username}",
        f"- **Link**: {normalized}",
        "",
        "---",
        "",
        content,
    ])

    return md


# --- WeChat ---

def _parse_weixin(html: str, url: str) -> dict:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, 'html.parser')

    title_elem = soup.find('h1', class_='rich_media_title') or soup.find('h1')
    title = title_elem.get_text(strip=True) if title_elem else ''

    author_elem = soup.find('a', id='js_name') or soup.find('span', class_='rich_media_meta_nickname')
    author = author_elem.get_text(strip=True) if author_elem else ''

    time_elem = soup.find('em', id='publish_time')
    publish_time = time_elem.get_text(strip=True) if time_elem else ''

    content_elem = soup.find('div', id='js_content') or soup.find('div', class_='rich_media_content')
    if content_elem:
        for elem in content_elem(['script', 'style']):
            elem.decompose()
        content = content_elem.get_text(separator='\n', strip=True)
    else:
        for elem in soup(['script', 'style', 'noscript']):
            elem.decompose()
        content = soup.get_text(separator='\n', strip=True)

    return {'title': title, 'author': author, 'publish_time': publish_time, 'content': content, 'url': url}


async def _fetch_weixin(client: httpx.AsyncClient, url: str) -> str:
    html = await fetch_raw(client, url)
    data = _parse_weixin(html, url)

    lines = [f"# {data['title']}", ""]
    if data['author']:
        lines.append(f"- **Author**: {data['author']}")
    if data['publish_time']:
        lines.append(f"- **Time**: {data['publish_time']}")
    lines.extend([f"- **Link**: {data['url']}", "", "---", "", data['content']])

    return '\n'.join(lines)


# --- YouTube ---

def _youtube_metadata(video_url: str) -> tuple[str, str, str]:
    """Free metadata: oEmbed title/channel, best-effort watch-page description."""
    title = ''
    channel = ''
    try:
        with httpx.Client(timeout=15, follow_redirects=True) as client:
            resp = client.get(
                "https://www.youtube.com/oembed",
                params={"url": video_url, "format": "json"},
            )
        if resp.status_code == 200:
            data = resp.json()
            title = (data.get("title") or "").strip()
            channel = (data.get("author_name") or "").strip()
    except (httpx.HTTPError, ValueError, OSError):
        pass

    description = ''
    try:
        with httpx.Client(timeout=30, follow_redirects=True) as client:
            resp = client.get(video_url)
        if resp.status_code == 200:
            description = parse_description(resp.text)
    except (httpx.HTTPError, OSError):
        pass
    return title, channel, description


def _fetch_youtube(url: str, lang: str = 'auto', captions: bool = True) -> str:
    video_id = extract_video_id(url)
    video_url = f"https://www.youtube.com/watch?v={video_id}"
    try:
        canonical_url = canonical_video_url(url)
    except ValueError:
        canonical_url = video_url
    title, channel, description = _youtube_metadata(video_url)

    lines = [f"# {title or video_id}", "", f"- **Video ID**: {video_id}"]
    if channel:
        lines.append(f"- **Channel**: {channel}")
    lines.append(f"- **Link**: {canonical_url}")
    lines.append("")

    if description:
        lines.extend(["## Description", "", description, ""])

    # One Oxylabs discovery POST at most. A caption failure or an empty
    # discovery is recorded in content: the link is still a successful fetch.
    if not captions:
        lines.extend(["## Subtitles", "", "*Captions disabled for this fetch*"])
    else:
        try:
            origin, track_lang, cues = fetch_captions(video_id, lang)
        except CaptionError as exc:
            lines.extend(["## Subtitles", "", f"*{exc}*"])
        else:
            lines.extend([f"## Subtitles ({origin}:{track_lang})", ""])
            lines.extend(cues or ["*Caption track has no text*"])

    return '\n'.join(lines)


# --- Generic page ---

def _extract_text_with_structure(elem) -> str:
    from bs4 import Comment, NavigableString

    preformatted: list[str] = []
    pre_marker = '\x00pre'
    source_text = elem.get_text()
    while pre_marker in source_text:
        pre_marker += '_'

    def render(node) -> str:
        if isinstance(node, Comment):
            return ''
        if isinstance(node, NavigableString):
            return re.sub(r'\s+', ' ', str(node))
        if node.name == 'br':
            return '\n'
        if node.name == 'pre':
            preformatted.append(node.get_text())
            return '\n\n' + pre_marker + str(len(preformatted) - 1) + '\x00\n\n'

        text = ''.join(render(child) for child in node.children)
        if node.name in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
            return '\n\n' + '#' * int(node.name[1]) + ' ' + text.strip() + '\n\n'
        if node.name in ('p', 'div', 'section', 'article', 'ul', 'ol', 'blockquote',
                         'table', 'tr', 'dl', 'dt', 'dd', 'figure', 'figcaption',
                         'caption', 'details', 'summary', 'hr'):
            return '\n\n' + text.strip() + '\n\n'
        if node.name in ('td', 'th'):
            return '\n' + text.strip()
        if node.name == 'li':
            return '\n- ' + text.strip()
        return text

    try:
        rendered = render(elem)
    except RecursionError:
        return elem.get_text(separator='\n', strip=True)

    lines = [line.strip() for line in rendered.splitlines()]
    result: list[str] = []
    prev_empty = False
    for line in lines:
        is_empty = not line.strip()
        if is_empty and prev_empty:
            continue
        result.append(line)
        prev_empty = is_empty
    text = '\n'.join(result).strip()
    # Restore preformatted text only after prose whitespace has been normalized.
    for index, content in enumerate(preformatted):
        text = text.replace(pre_marker + str(index) + '\x00', content)
    return text


def _parse_page(html: str, url: str) -> dict:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, 'html.parser')

    title = ''
    title_elem = soup.find('title')
    if title_elem:
        title = title_elem.get_text(strip=True)
    if not title:
        h1 = soup.find('h1')
        if h1:
            title = h1.get_text(strip=True)

    for elem in soup(['script', 'style', 'noscript', 'nav', 'footer', 'header', 'aside']):
        elem.decompose()

    main = (
        soup.find('main')
        or soup.find('article')
        or soup.find('div', class_=re.compile(r'content|post|article|entry', re.I))
        or soup.find('body')
    )
    content = _extract_text_with_structure(main) if main else soup.get_text(separator='\n', strip=True)
    return {'title': title, 'content': content, 'url': url}


def _url_to_path(url: str) -> tuple[str, str]:
    parsed = urlparse(url)
    host = parsed.netloc.replace(':', '_')
    path = parsed.path.strip('/')
    if not path:
        return f"https/{host}", "index"
    if path.endswith('.html') or path.endswith('.htm'):
        path = path.rsplit('.', 1)[0]
    parts = path.rsplit('/', 1)
    if len(parts) == 1:
        return f"https/{host}", parts[0]
    return f"https/{host}/{parts[0]}", parts[1]


async def _fetch_page(client: httpx.AsyncClient, url: str) -> str:
    html = await fetch_raw(client, url)
    data = _parse_page(html, url)

    md = '\n'.join([f"# {data['title']}", "", f"- **Link**: {data['url']}", "", "---", "", data['content']])

    return md


# --- Dispatch ---

async def _run(url: str, page: int, lang: str, captions: bool = True, cookies: list[dict] | None = None) -> str:
    source = _detect_source(url)

    if source == 'youtube':
        return _fetch_youtube(url, lang, captions=captions)
    if source == 'zhihu':
        raise Exception("Zhihu blocks scraping (403 Forbidden). Please copy-paste the content manually.")

    async with httpx.AsyncClient() as client:
        if source == 'weixin':
            return await _fetch_weixin(client, url)
        if source == 'bilibili':
            return await _fetch_bilibili(client, _extract_bvid(url), page, cookies=cookies)
        if source == 'twitter':
            return await _fetch_twitter(client, url)
        return await _fetch_page(client, url)


def _extract_title(md: str) -> str:
    for line in md.splitlines():
        line = line.strip()
        if line.startswith('# '):
            return line[2:].strip()
        if line:
            break
    return ''


@click.command('fetch')
@click.argument('url')
@click.option('--page', '-p', type=int, default=1,
              help='Page number (for Bilibili multi-part videos).')
@click.option('--lang', '-l', default='auto',
              help='Preferred subtitle language for YouTube (default: auto selects the '
                   'original uploader track, excluding AI-translated tracks; pass a code '
                   'like en or zh-Hans to force one).')
@click.option('--no-captions', is_flag=True,
              help='Skip the Oxylabs YouTube caption request; metadata only.')
@click.option('--refresh', is_flag=True,
              help='Re-fetch and overwrite existing content for this link. Without it '
                   'existing content is never overwritten (YouTube reuses it before any '
                   'request; other sources hit the API overwrite guard).')
@click.option('--json', 'json_output', is_flag=True,
              help='Emit one-line JSON {status,title,link_id,content_key,s3_uri,path,reused,error} '
                   'on stdout instead of the human "Saved: ..." line. path is the s3:// URI.')
@click.option('--link-id', default=None, help='Existing link_id to write under.')
@click.option('--activity-id', default=None, help='Existing activity_id for per-activity content.')
@click.option('--markdown-stdin', is_flag=True,
              help='Write markdown from stdin verbatim (requires --link-id). Skips source fetch.')
@click.option('--cookies-stdin', is_flag=True,
              help='Read Bilibili cookies from stdin as JSON. Bilibili only; '
                   'mutually exclusive with --markdown-stdin.')
@click.option('--cookies-from-mac', is_flag=True,
              help='Fetch Bilibili cookies from the Mac GUI watcher via ssh, using the host cookie '
                   'cache when valid. Bilibili only.')
@click.option('--refresh-cookies', is_flag=True,
              help='Ignore the cached Bilibili cookies and fetch fresh ones from the Mac, '
                   'overwriting the cache. Requires --cookies-from-mac and a Bilibili URL.')
@click.option('--no-cookie-cache', is_flag=True,
              help='Bypass the host Bilibili cookie cache (do not read, write, or delete it); '
                   'still fetch from the Mac. Requires --cookies-from-mac and a Bilibili URL.')
def link_fetch(url: str, page: int, lang: str, no_captions: bool, refresh: bool, json_output: bool, link_id: str | None, activity_id: str | None, markdown_stdin: bool, cookies_stdin: bool, cookies_from_mac: bool, refresh_cookies: bool, no_cookie_cache: bool):
    """Fetch URL content and save it as markdown in S3.

    The API stores `lifelog/link/<link_id>/content.md`. Nothing is written locally.

    Source dispatch:

    \b
    - mp.weixin.qq.com → Oxylabs + WeChat parser
    - bilibili.com    → Bilibili API (Chrome cookies)
    - youtube.com / youtu.be → Oxylabs captions (+ oEmbed metadata)
    - x.com / twitter.com → Jina AI reader
    - other           → Oxylabs + generic HTML extractor

    Requires OXYLABS_USERNAME / OXYLABS_PASSWORD in env (or ~/.y-agent/config.toml)
    for every source except Twitter. YouTube needs them only for captions;
    without them the fetch records a no-captions note.

    YouTube URLs are canonicalized to `https://youtu.be/<id>` (except `/shorts/`).
    Before fetching, the existing link/content for that video ID is reused when
    present and `--refresh` is not passed: no Oxylabs POST, no new visit, no
    content rewrite. `--refresh` allows fetching and overwriting existing content.

    YouTube sends at most one Oxylabs `youtube_subtitles` discovery request per
    fetch. `--lang` defaults to `auto` (original uploader track first, excluding
    AI-translated tracks); an explicit code overrides it. `--no-captions` skips
    the request (there is no second attempt either way).
    """
    global CURRENT_LINK_ID, CURRENT_ACTIVITY_ID
    load_dotenv()

    url = normalize_url(url)
    is_youtube = _detect_source(url) == 'youtube'
    if is_youtube:
        try:
            url = canonical_video_url(url)
        except ValueError:
            pass

    if markdown_stdin and (cookies_stdin or cookies_from_mac):
        _cli_error(
            "--cookies-stdin and --cookies-from-mac cannot be combined with --markdown-stdin",
            json_output,
        )
        return
    if refresh_cookies or no_cookie_cache:
        error = None
        if refresh_cookies and no_cookie_cache:
            error = "--refresh-cookies and --no-cookie-cache are mutually exclusive"
        elif markdown_stdin:
            error = "--refresh-cookies and --no-cookie-cache cannot be combined with --markdown-stdin"
        elif cookies_stdin:
            error = "--refresh-cookies and --no-cookie-cache cannot be combined with --cookies-stdin"
        elif not cookies_from_mac:
            error = "--refresh-cookies and --no-cookie-cache require --cookies-from-mac"
        if error:
            _cli_error(error, json_output)
            return
    if (cookies_stdin or cookies_from_mac) and _detect_source(url) != 'bilibili':
        _cli_error(
            "--cookies-stdin and --cookies-from-mac are only valid for Bilibili URLs",
            json_output,
        )
        return

    if markdown_stdin:
        if not link_id:
            error = "--markdown-stdin requires --link-id"
            if json_output:
                click.echo(json.dumps(_error_payload(error)))
                return
            raise click.ClickException(error)
        try:
            CURRENT_LINK_ID = link_id
            CURRENT_ACTIVITY_ID = activity_id
            content = click.get_text_stream('stdin').read()
            title = _extract_title(content) or None
            meta = _upload_content(url, title, content, force=refresh)
        except Exception as e:
            if json_output:
                click.echo(json.dumps(_error_payload(str(e))))
                return
            raise click.ClickException(str(e)) from e
        if json_output:
            click.echo(json.dumps(_done_payload(
                title, meta, reused=bool(meta.get("reused")), link_id=CURRENT_LINK_ID,
            )))
            return
        click.echo(f"Reused: {meta.get('s3_uri') or meta.get('content_key')}" if meta.get("reused")
                   else f"Saved: {meta.get('s3_uri') or meta.get('content_key')}")
        return

    existing = None
    if is_youtube:
        try:
            existing = _resolve_youtube_existing(extract_video_id(url))
        except Exception as e:
            if json_output:
                click.echo(json.dumps(_error_payload(str(e))))
                return
            raise click.ClickException(str(e)) from e
        if existing and existing.get("content_key") and not refresh:
            title = existing.get("title")
            target_link_id = existing.get("link_id")
            if link_id or activity_id:
                target_link_id = link_id or existing.get("link_id")
                try:
                    _record_reused_target(
                        target_link_id,
                        activity_id,
                        existing["content_key"],
                        url,
                    )
                except Exception as e:
                    if json_output:
                        click.echo(json.dumps(_error_payload(str(e))))
                        return
                    raise click.ClickException(str(e)) from e
            if json_output:
                click.echo(json.dumps(_done_payload(
                    title, existing, reused=True, link_id=target_link_id,
                )))
                return
            click.echo(f"Reused: {existing.get('s3_uri') or existing.get('content_key')}")
            return

    if _detect_source(url) not in ('youtube', 'twitter'):
        if not os.environ.get('OXYLABS_USERNAME') or not os.environ.get('OXYLABS_PASSWORD'):
            if json_output:
                click.echo(json.dumps(_error_payload(
                    "OXYLABS_USERNAME and OXYLABS_PASSWORD must be set",
                )))
                return
            raise click.ClickException("OXYLABS_USERNAME and OXYLABS_PASSWORD must be set")

    try:
        fetch_url = url
        if link_id:
            # Pipeline download path: writing content for an already-recorded link.
            # Do not record a new visit — leave visit history untouched.
            CURRENT_LINK_ID = link_id
            CURRENT_ACTIVITY_ID = activity_id
        elif existing:
            # Reuse the existing link/activity row for a known YouTube video
            # (refresh, or no content yet) without adding a new visit.
            CURRENT_LINK_ID = existing["link_id"]
            CURRENT_ACTIVITY_ID = existing.get("activity_id")
            fetch_url = existing.get("url") or url
        else:
            # Interactive fetch: record a 'fetch' visit (third visit channel) and
            # use the returned link_id. Per-activity content path only for query-param
            # URLs (url != base_url), so content is stored per activity.
            visit = api_request("POST", "/api/link/visit", json={"url": url}).json()
            CURRENT_LINK_ID = visit["link_id"]
            CURRENT_ACTIVITY_ID = visit["activity_id"] if url != visit.get("base_url") else None
        cookies = None
        cookie_source = None
        if cookies_stdin:
            cookies = _parse_cookies_stdin(click.get_text_stream('stdin').read())
        elif cookies_from_mac:
            resolution = resolve_bilibili_cookies(
                refresh=refresh_cookies,
                no_cache=no_cookie_cache,
            )
            cookies = resolution.cookies
            cookie_source = resolution.source
        try:
            content = asyncio.run(_run(url, page, lang, captions=not no_captions, cookies=cookies))
        except BilibiliAuthError as auth_error:
            if not (cookies_from_mac and cookie_source == 'cache'):
                raise
            invalidate_bilibili_cookie_cache()
            fresh = resolve_bilibili_cookies(refresh=True)
            try:
                content = asyncio.run(
                    _run(url, page, lang, captions=not no_captions, cookies=fresh.cookies),
                )
            except BilibiliAuthError:
                invalidate_bilibili_cookie_cache()
                raise auth_error from None
        title = _extract_title(content) or None
        meta = _upload_content(fetch_url, title, content, force=refresh)
    except Exception as e:
        if json_output:
            click.echo(json.dumps(_error_payload(str(e))))
            return
        raise click.ClickException(str(e)) from e

    if json_output:
        click.echo(json.dumps(_done_payload(
            title, meta, reused=bool(meta.get("reused")), link_id=CURRENT_LINK_ID,
        )))
        return

    if meta.get("reused"):
        click.echo(f"Reused: {meta.get('s3_uri') or meta.get('content_key')}")
    else:
        click.echo(f"Saved: {meta.get('s3_uri') or meta.get('content_key')}")
