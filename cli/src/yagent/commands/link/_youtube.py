"""YouTube subtitle utilities."""

import json
import os
import re
from urllib.parse import urlparse, parse_qs

import httpx


OXYLABS_ENDPOINT = 'https://realtime.oxylabs.io/v1/queries'
OXYLABS_TIMEOUT = 150

# Oxylabs `youtube_subtitles` result codes for unavailable videos.
_ERROR_LABELS = {
    11201: 'video deleted',
    11203: 'private video',
    11204: 'geo-restricted video',
    11205: 'live stream',
    11206: 'age-restricted video',
    11207: 'member-only video',
    11208: 'Premium-only video',
}

_ORIGINS = ('uploader_provided', 'auto_generated')


class CaptionError(Exception):
    """Classified caption outcome; the message is safe to render in content."""


def extract_video_id(url: str) -> str:
    """Extract video ID from YouTube URL formats (watch, youtu.be, embed, /v/, shorts, live)."""
    parsed = urlparse(url)

    if parsed.netloc in ('youtu.be', 'www.youtu.be'):
        return parsed.path.lstrip('/')

    if parsed.netloc in ('youtube.com', 'www.youtube.com', 'm.youtube.com'):
        if parsed.path == '/watch':
            qs = parse_qs(parsed.query)
            if 'v' in qs:
                return qs['v'][0]

        match = re.match(r'^/(embed|v|shorts|live)/([^/?]+)', parsed.path)
        if match:
            return match.group(2)

    raise ValueError(f"Could not extract video ID from URL: {url}")


def _pick_track(content: dict, lang: str) -> tuple[str, str, list]:
    """Best track: uploader first (preferring `lang`), auto only if no uploader track."""
    for origin in _ORIGINS:
        langs = content.get(origin)
        if not isinstance(langs, dict):
            continue
        tracks = {
            code: track
            for code, track in langs.items()
            if isinstance(track, dict) and track.get('events')
        }
        if not tracks:
            continue
        if lang in tracks:
            code = lang
        else:
            preferred = sorted(c for c in tracks if c.startswith(f'{lang}-'))
            code = preferred[0] if preferred else sorted(tracks)[0]
        return origin, code, tracks[code]['events']
    raise CaptionError("no caption track in the discovery response")


def _cue_lines(events: list) -> list[str]:
    """Plain deduped cue text from YouTube json3 events."""
    lines: list[str] = []
    prev = None
    for event in events:
        text = ''.join(seg.get('utf8', '') for seg in event.get('segs') or [])
        text = ' '.join(text.split())
        if text and text != prev:
            lines.append(text)
            prev = text
    return lines


def fetch_captions(video_id: str, lang: str = 'en') -> tuple[str, str, list[str]]:
    """One Oxylabs `youtube_subtitles` discovery POST; return (origin, lang, cues).

    The discovery request omits `language_code`, so it returns every track in a
    single call. Never retries and never guesses a second language code.
    """
    username = os.environ.get('OXYLABS_USERNAME')
    password = os.environ.get('OXYLABS_PASSWORD')
    if not username or not password:
        raise CaptionError("Oxylabs credentials not configured")

    payload = {'source': 'youtube_subtitles', 'query': video_id, 'context': []}
    try:
        with httpx.Client(timeout=OXYLABS_TIMEOUT, follow_redirects=False) as client:
            resp = client.post(OXYLABS_ENDPOINT, auth=(username, password), json=payload)
    except httpx.HTTPError as exc:
        raise CaptionError(f"caption request failed: {type(exc).__name__}") from exc

    if resp.status_code != 200:
        raise CaptionError(f"caption request failed: HTTP {resp.status_code}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise CaptionError("caption request failed: non-JSON response") from exc

    # A malformed body must surface as a classified outcome, never as an
    # uncaught exception: the CLI would report a failed fetch and the pipeline
    # retry (DOWNLOAD_ATTEMPTS=2) would spend a second billed POST.
    try:
        return _parse_caption_response(data, lang)
    except CaptionError:
        raise
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        raise CaptionError("caption request failed: malformed response") from exc


def _parse_caption_response(data: object, lang: str) -> tuple[str, str, list[str]]:
    results = (data.get('results') or []) if isinstance(data, dict) else []
    if not isinstance(results, list):
        raise CaptionError("caption request failed: malformed response")
    codes = [result.get('status_code') if isinstance(result, dict) else None for result in results]
    if codes != [200]:
        code = codes[0] if codes else None
        label = _ERROR_LABELS.get(code)
        detail = f"{label} (status_code {code})" if label else f"result status {codes}"
        raise CaptionError(f"caption request failed: {detail}")

    content = results[0].get('content') or {}
    if not isinstance(content, dict):
        raise CaptionError("no caption track in the discovery response")
    origin, track_lang, events = _pick_track(content, lang)
    return origin, track_lang, _cue_lines(events)


def parse_short_description(html: str) -> str:
    match = re.search(r'"shortDescription":"((?:[^"\\]|\\.)*)"', html)
    if not match:
        return ''
    try:
        return json.loads(f'"{match.group(1)}"').strip()
    except ValueError:
        return ''
