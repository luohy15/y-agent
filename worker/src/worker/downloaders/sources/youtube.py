"""YouTube metadata, captions and content rendering."""

import json
import os
import re
from urllib.parse import parse_qs, urlparse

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
        video_id = parsed.path.lstrip('/').split('/')[0]
        if video_id:
            return video_id

    if parsed.netloc in ('youtube.com', 'www.youtube.com', 'm.youtube.com'):
        if parsed.path == '/watch':
            qs = parse_qs(parsed.query)
            if 'v' in qs and qs['v'][0].strip():
                return qs['v'][0].strip()

        match = re.match(r'^/(embed|v|shorts|live)/([^/?]+)', parsed.path)
        if match:
            return match.group(2)

    raise ValueError(f"Could not extract video ID from URL: {url}")


def canonical_video_url(url: str) -> str:
    """Canonical `https://youtu.be/<id>` for video URLs; `/shorts/<id>` stays unchanged."""
    if urlparse(url).path.startswith('/shorts/'):
        return url
    return f"https://youtu.be/{extract_video_id(url)}"


# AI-translated caption tracks announce themselves in the first non-empty cue.
_AI_TRANSLATION_RE = re.compile(
    r"(?:"
    r"(?:translat(?:ed|ion)|generated|created|produced|dubbed)[^.\n]{0,40}"
    r"\b(?:by|with|using)\s+(?:ai|artificial intelligence)\b"
    r"|\b(?:ai|artificial intelligence)[- ](?:translat(?:ed|ion)|generated|dubbed)\b"
    r"|machine[- ]translated|auto[- ]translated"
    r"|(?:翻译|字幕)[^。\n]{0,20}(?:由\s*)?ai\s*(?:翻译|生成)"
    r"|(?:由\s*)?ai\s*(?:翻译|生成)"
    r")",
    re.IGNORECASE,
)


def _track_declared_ai_translation(events: list) -> bool:
    for event in events:
        text = ''.join(seg.get('utf8', '') for seg in event.get('segs') or [])
        text = ' '.join(text.split())
        if text:
            return bool(_AI_TRANSLATION_RE.search(text))
    return False


def _pick_track(content: dict, lang: str) -> tuple[str, str, list]:
    """Pick a caption track.

    `auto` prefers `uploader_provided` over `auto_generated`, excludes tracks
    whose first non-empty cue declares AI translation when an undeclared track
    exists, and keeps response order for ties. An explicit language code keeps
    the old exact / prefix / sorted fallback behavior.
    """
    if lang == 'auto':
        candidates: list[tuple[str, str, list]] = []
        for origin in _ORIGINS:
            langs = content.get(origin)
            if not isinstance(langs, dict):
                continue
            for code, track in langs.items():
                if isinstance(track, dict) and track.get('events'):
                    candidates.append((origin, code, track['events']))
        if not candidates:
            raise CaptionError("no caption track in the discovery response")
        declared = [_track_declared_ai_translation(events) for _, _, events in candidates]
        if any(not flag for flag in declared):
            candidates = [
                item for item, flag in zip(candidates, declared, strict=True) if not flag
            ]
        origin, code, events = candidates[0]
        return origin, code, events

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


def _format_timestamp(ms: int) -> str:
    total_ms = max(0, int(ms or 0))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"


def _cue_lines(events: list) -> list[str]:
    """Timestamped deduped cue lines from YouTube json3 events."""
    lines: list[str] = []
    prev = None
    for event in events:
        text = ''.join(seg.get('utf8', '') for seg in event.get('segs') or [])
        text = ' '.join(text.split())
        if text and text != prev:
            start = event.get('tStartMs') or 0
            duration = event.get('dDurationMs') or 0
            lines.append(
                f"[{_format_timestamp(start)} --> {_format_timestamp(start + duration)}] {text}"
            )
            prev = text
    return lines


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


def fetch_captions(video_id: str, lang: str = 'auto') -> tuple[str, str, list[str]]:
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
    # uncaught exception: a failed fetch would spend a second billed POST.
    try:
        return _parse_caption_response(data, lang)
    except CaptionError:
        raise
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        raise CaptionError("caption request failed: malformed response") from exc


def parse_description(html: str) -> str:
    """Parse the watch-page description from ytInitialData's attributedDescription."""
    match = re.search(
        r'"attributedDescription"\s*:\s*\{\s*"content"\s*:\s*"((?:[^"\\]|\\.)*)"',
        html,
    )
    if not match:
        return ''
    try:
        return json.loads(f'"{match.group(1)}"').strip()
    except ValueError:
        return ''


def youtube_metadata(video_url: str) -> tuple[str, str, str]:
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


def fetch_youtube(url: str, lang: str = 'auto', captions: bool = True) -> str:
    video_id = extract_video_id(url)
    video_url = f"https://www.youtube.com/watch?v={video_id}"
    try:
        canonical_url = canonical_video_url(url)
    except ValueError:
        canonical_url = video_url
    title, channel, description = youtube_metadata(video_url)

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
