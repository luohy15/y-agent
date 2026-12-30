import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable, List, Optional
from urllib.parse import urlparse
from loguru import logger

def get_unix_timestamp() -> int:
    """Get current time as 13-digit unix timestamp (milliseconds)"""
    return int(time.time() * 1000)


# --- Unified time-filter helper (see todo 2052) -----------------------------

_TIME_FILTER_DATE_FMT = "%Y-%m-%d"
_TIME_FILTER_DATETIME_FMTS = ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M")


def _time_filter_tz(tz_name: Optional[str] = None):
    """Resolve the local timezone: an explicit IANA `tz_name` (e.g. a client's
    browser timezone) takes precedence over the configured Y_AGENT_TIMEZONE,
    which falls back to system local. An unrecognized `tz_name` falls back the
    same way, matching the existing Y_AGENT_TIMEZONE behavior."""
    from dateutil import tz as dateutil_tz
    name = tz_name or os.getenv("Y_AGENT_TIMEZONE")
    if name:
        tz = dateutil_tz.gettz(name)
        if tz:
            return tz
    return dateutil_tz.tzlocal()


def local_today(tz: Optional[str] = None):
    """Today's date in `tz` if given, else the configured timezone
    (Y_AGENT_TIMEZONE), falling back to system local — the single source for
    "today" shared by the usage write path (model_usage_window) and the read
    path (time_range's relative day resolution), which previously disagreed by
    a day for 8 hours after local midnight (todo 2953). Callers that omit `tz`
    (CLI, agent, routines) are unaffected."""
    return datetime.now(_time_filter_tz(tz)).date()


def _parse_time_filter_input(value: str, tz: Optional[str] = None) -> tuple[datetime, bool]:
    """Parse a local-tz date or datetime string. Returns (utc_dt, is_date_only)."""
    local_tz = _time_filter_tz(tz)
    for fmt in _TIME_FILTER_DATETIME_FMTS:
        try:
            dt = datetime.strptime(value, fmt).replace(tzinfo=local_tz)
            return dt.astimezone(timezone.utc), False
        except ValueError:
            continue
    try:
        dt = datetime.strptime(value, _TIME_FILTER_DATE_FMT).replace(tzinfo=local_tz)
        return dt.astimezone(timezone.utc), True
    except ValueError as e:
        raise ValueError(
            f"Cannot parse date/datetime: {value!r} (expected YYYY-MM-DD or YYYY-MM-DDTHH:MM[:SS])"
        ) from e


def _emit_time_filter_value(dt: datetime, field_type: str):
    if field_type == "iso":
        return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"
    if field_type == "unix_ms":
        return int(dt.timestamp() * 1000)
    raise ValueError(f"Unknown field_type: {field_type!r}")


def apply_time_filter(
    query,
    field,
    on: Optional[str] = None,
    from_: Optional[str] = None,
    to: Optional[str] = None,
    *,
    field_type: str = "iso",
    tz: Optional[str] = None,
):
    """Apply a unified time-range filter to a SQLAlchemy query.

    Inputs are local-tz: an explicit `tz` (IANA name, e.g. a client's browser
    timezone) overrides the configured Y_AGENT_TIMEZONE for this call only.
    Omitting `tz` preserves existing behavior byte-for-byte (CLI / agent /
    routine callers are unaffected).
    - `on`    : 'YYYY-MM-DD' — restricts to the full local day on `field`
    - `from_` : 'YYYY-MM-DD' (start-of-day) or 'YYYY-MM-DDTHH:MM[:SS]' — closed
                lower bound
    - `to`    : 'YYYY-MM-DD' → next-day-start exclusive (covers the whole day);
                'YYYY-MM-DDTHH:MM[:SS]' → exact half-open upper bound

    `field_type` selects the stored representation:
    - `"iso"`     → UTC ISO 8601 strings (default)
    - `"unix_ms"` → unix milliseconds (int)

    `on` takes precedence and is mutually exclusive with `from_/to` by convention
    (callers / CLI enforce; here we apply whichever is set).
    """
    if on is not None:
        start_dt, is_date = _parse_time_filter_input(on, tz)
        if not is_date:
            raise ValueError(f"`on` requires YYYY-MM-DD, got: {on!r}")
        end_dt = start_dt + timedelta(days=1)
        query = query.filter(field >= _emit_time_filter_value(start_dt, field_type))
        query = query.filter(field < _emit_time_filter_value(end_dt, field_type))
        return query

    if from_ is not None:
        start_dt, _ = _parse_time_filter_input(from_, tz)
        query = query.filter(field >= _emit_time_filter_value(start_dt, field_type))

    if to is not None:
        end_dt, is_date = _parse_time_filter_input(to, tz)
        if is_date:
            end_dt = end_dt + timedelta(days=1)
        query = query.filter(field < _emit_time_filter_value(end_dt, field_type))

    return query

def format_utc_iso8601(value: datetime) -> str:
    """UTC ISO 8601 with ms precision and Z suffix, comparable as a string."""
    now = value.astimezone(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def get_utc_iso8601_timestamp() -> str:
    """Get current UTC time as ISO 8601 string with ms precision and Z suffix.
    Example: '2025-04-28T04:08:29.568Z'
    """
    return format_utc_iso8601(datetime.now(timezone.utc))

def generate_id() -> str:
    """Generate a unique ID (6 hex characters)."""
    import uuid
    return uuid.uuid4().hex[:6]


def generate_unique_id(exists, attempts: int = 5) -> str:
    """Mint a 6-hex id that does not collide according to `exists(id)`.

    Retries with a fresh `generate_id()` up to `attempts` times. The authoritative
    guard for chat rows is still the DB unique constraint (see insert_chat); this
    pre-check only avoids the common case before the write.
    """
    if attempts < 1:
        raise ValueError(f"attempts must be >= 1, got {attempts}")
    for _ in range(attempts):
        candidate = generate_id()
        if not exists(candidate):
            return candidate
    raise RuntimeError(f"Failed to generate a unique id after {attempts} attempts")


def mint_link_ids(n: int, existing_ids: Iterable[str] = ()) -> List[str]:
    """Mint `n` distinct 6-hex ids, none of them in `existing_ids`.

    Pure (no DB access): the caller supplies the ids already taken, so a batch
    insert can pre-check them in one query instead of letting a 6-hex birthday
    collision abort the whole transaction (todo 4630). The DB unique constraint
    remains the final guard.
    """
    if n < 0:
        raise ValueError(f"n must be >= 0, got {n}")
    taken = set(existing_ids)
    minted: List[str] = []
    attempts = 0
    max_attempts = max(1000, n * 20)
    while len(minted) < n:
        if attempts >= max_attempts:
            raise RuntimeError(
                f"Failed to mint {n} link ids avoiding {len(taken)} taken ids "
                f"after {attempts} attempts"
            )
        attempts += 1
        candidate = generate_id()
        if candidate in taken:
            continue
        taken.add(candidate)
        minted.append(candidate)
    return minted


_BASE62_CHARS = 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789'

def generate_long_id(length: int = 22) -> str:
    """Generate a URL-safe base62 ID.

    Uses base62 characters (a-z, A-Z, 0-9) for compact, readable IDs.
    22 characters provides ~131 bits of entropy (62^22 ≈ 2^131).
    """
    import secrets
    return ''.join(secrets.choice(_BASE62_CHARS) for _ in range(length))

def generate_message_id() -> str:
    """Generate a unique message ID in format msg_{timestamp}_{random8chars}"""
    import random
    import string
    chars = string.ascii_lowercase + string.digits
    rand = ''.join(random.choices(chars, k=8))
    return f"msg_{int(time.time() * 1000)}_{rand}"


def markdown_to_telegram_html(text: str) -> str:
    """Convert standard Markdown to Telegram-compatible HTML.

    Telegram HTML supports: <b>, <i>, <s>, <code>, <pre>, <a>.
    Unsupported elements (headings, lists, tables, etc.) are converted to
    readable plain-text equivalents using regex.
    """
    placeholders = []

    def _add_placeholder(html: str) -> str:
        idx = len(placeholders)
        placeholders.append(html)
        return f"\x00PH{idx}\x00"

    # Fenced code blocks: ```lang\n...\n``` (protect from further processing)
    def _sub_pre(m):
        code = m.group(1)
        escaped = code.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
        return _add_placeholder(f"<pre>{escaped}</pre>")
    text = re.sub(r'```(?:\w*)\n([\s\S]*?)```', _sub_pre, text)

    # Tables: header + separator + rows → aligned monospace block via <pre>
    # Must run before inline code so backticks in cells are preserved as-is.
    def _sub_table(m):
        rows = m.group(0).strip().split('\n')
        parsed = []
        for row in rows:
            if re.match(r'^\|[\s\-:|]+\|$', row):
                continue
            cells = [re.sub(r'`([^`]+)`', r'\1', c.strip()) for c in row.strip('|').split('|')]
            parsed.append(cells)
        if not parsed:
            return m.group(0)
        col_count = max(len(r) for r in parsed)
        widths = [0] * col_count
        for row in parsed:
            for i, cell in enumerate(row):
                if i < col_count:
                    widths[i] = max(widths[i], len(cell))
        lines = []
        for ri, row in enumerate(parsed):
            parts = [row[i].ljust(widths[i]) if i < len(row) else ' ' * widths[i] for i in range(col_count)]
            lines.append(' | '.join(parts))
            if ri == 0:
                lines.append('-+-'.join('-' * w for w in widths))
        table_text = '\n'.join(lines)
        escaped = table_text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
        return _add_placeholder(f"<pre>{escaped}</pre>")
    text = re.sub(r'(?m)(^\|.+\|$\n?){2,}', _sub_table, text)

    # Inline code: `...` (protect from further processing)
    def _sub_code(m):
        code = m.group(1)
        escaped = code.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
        return _add_placeholder(f"<code>{escaped}</code>")
    text = re.sub(r'`([^`]+)`', _sub_code, text)

    # --- Line-level syntax (before HTML escaping) ---

    # Headings: # text → **text** (will become <b> later)
    text = re.sub(r'(?m)^#{1,6}\s+(.+)$', r'**\1**', text)

    # Horizontal rules
    text = re.sub(r'(?m)^[\s]*([-*_]){3,}\s*$', '—' * 20, text)

    # Checkboxes (before bullet conversion)
    text = re.sub(r'(?m)^(\s*)[-*]\s+\[x\]\s+', r'\1✅ ', text)
    text = re.sub(r'(?m)^(\s*)[-*]\s+\[ \]\s+', r'\1⬜ ', text)

    # Bullet lists: - item or * item → • item
    text = re.sub(r'(?m)^(\s*)[-*]\s+', lambda m: m.group(1) + '• ', text)

    # Blockquotes: > text → ┃ text
    text = re.sub(r'(?m)^>\s?(.*)$', r'┃ \1', text)

    # --- HTML escape ---
    text = text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')

    # --- Inline formatting ---
    text = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', text)
    text = re.sub(r'__(.+?)__', r'<b>\1</b>', text)
    text = re.sub(r'(?<!\w)\*(.+?)\*(?!\w)', r'<i>\1</i>', text)
    text = re.sub(r'(?<!\w)_(.+?)_(?!\w)', r'<i>\1</i>', text)
    text = re.sub(r'~~(.+?)~~', r'<s>\1</s>', text)
    text = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', r'<a href="\2">\1</a>', text)

    # Restore placeholders
    for i, ph in enumerate(placeholders):
        text = text.replace(f"\x00PH{i}\x00", ph)

    return text


def get_telegram_bot_token() -> str:
    """Get Telegram bot token from environment."""
    return os.environ.get("TELEGRAM_BOT_TOKEN_DEV", os.getenv("TELEGRAM_BOT_TOKEN", ""))


@dataclass
class TelegramSendResult:
    """Structured transport outcome for a Telegram sendMessage call (no credentials)."""

    ok: bool
    provider_code: Optional[str] = None
    failure_reason: Optional[str] = None
    retry_count: int = 0
    chunk_count: int = 0
    recipient: Optional[str] = None
    message_id: Optional[str] = None

    def __bool__(self):
        return self.ok


def _parse_telegram_response(resp):
    status_code = getattr(resp, "status_code", None)
    code_str = str(status_code) if status_code is not None else None
    try:
        data = resp.json()
    except Exception:
        return False, code_str, f"http_{code_str}" if code_str else "invalid_json", None
    if not isinstance(data, dict):
        return False, code_str, f"http_{code_str}" if code_str else "invalid_payload", None
    result = data.get("result") if isinstance(data.get("result"), dict) else {}
    message_id = result.get("message_id")
    message_id = str(message_id) if message_id is not None else None
    if getattr(resp, "is_success", False) and data.get("ok") is True:
        return True, code_str or "200", None, message_id
    err_code = data.get("error_code")
    code = str(err_code) if err_code is not None else code_str
    desc = data.get("description")
    desc_str = desc.strip()[:120] if isinstance(desc, str) and desc.strip() else None
    return False, code, desc_str, message_id


def send_telegram_message_detailed(bot_token: str, chat_id, text: str) -> TelegramSendResult:
    """Bounded text delivery returning structured status, code, reason, and retry count.

    Never includes `bot_token` in any returned field or error message.
    """
    import httpx

    recipient = str(chat_id) if chat_id is not None and str(chat_id) else None
    if not bot_token or not chat_id or not text:
        return TelegramSendResult(
            ok=False, failure_reason="telegram_missing_target", recipient=recipient,
        )
    html_text = markdown_to_telegram_html(text)
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    max_len = 4096
    html_chunks = [html_text[i:i + max_len] for i in range(0, len(html_text), max_len)]
    plain_chunks = [text[i:i + max_len] for i in range(0, len(text), max_len)]
    chunk_count = len(html_chunks)
    retry_count = 0
    message_id = None
    try:
        with httpx.Client() as client:
            for i, chunk in enumerate(html_chunks):
                payload = {"chat_id": chat_id, "text": chunk, "parse_mode": "HTML"}
                resp = client.post(url, json=payload)
                api_ok, code, desc, sent_id = _parse_telegram_response(resp)
                if not api_ok:
                    retry_count += 1
                    fallback_payload = {
                        "chat_id": chat_id,
                        "text": plain_chunks[i] if i < len(plain_chunks) else chunk,
                    }
                    resp = client.post(url, json=fallback_payload)
                    api_ok, code, desc, sent_id = _parse_telegram_response(resp)
                if not api_ok:
                    safe_desc = desc.replace(bot_token, "[redacted]") if desc and bot_token else desc
                    if code and safe_desc:
                        reason = f"telegram_{code}:{safe_desc}"
                    elif code:
                        reason = f"telegram_{code}"
                    else:
                        reason = safe_desc or "telegram_rejected"
                    return TelegramSendResult(
                        ok=False,
                        provider_code=code,
                        failure_reason=reason[:200],
                        retry_count=retry_count,
                        chunk_count=chunk_count,
                        recipient=recipient,
                        message_id=message_id,
                    )
                if message_id is None and sent_id:
                    message_id = sent_id
    except Exception as exc:
        return TelegramSendResult(
            ok=False,
            failure_reason=f"telegram_error:{type(exc).__name__}",
            retry_count=retry_count,
            chunk_count=chunk_count,
            recipient=recipient,
            message_id=message_id,
        )
    return TelegramSendResult(
        ok=True,
        provider_code="200",
        retry_count=retry_count,
        chunk_count=chunk_count,
        recipient=recipient,
        message_id=message_id,
    )


def send_telegram_message_checked(bot_token: str, chat_id, text: str) -> bool:
    """Bounded text delivery with an explicit transport outcome, never DTO mutation."""
    return send_telegram_message_detailed(bot_token, chat_id, text).ok


def send_telegram_message(bot_token: str, chat_id, text: str, *, checked=False):
    """Send a message to Telegram with HTML formatting, chunking, and plain-text fallback."""
    import httpx

    html_text = markdown_to_telegram_html(text)
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    MAX_LEN = 4096
    html_chunks = [html_text[i:i + MAX_LEN] for i in range(0, len(html_text), MAX_LEN)]
    plain_chunks = [text[i:i + MAX_LEN] for i in range(0, len(text), MAX_LEN)]

    with httpx.Client() as client:
        for i, chunk in enumerate(html_chunks):
            payload = {"chat_id": chat_id, "text": chunk, "parse_mode": "HTML"}
            resp = client.post(url, json=payload)
            if not resp.is_success or (checked and resp.json().get("ok") is not True):
                fallback_payload = {"chat_id": chat_id, "text": plain_chunks[i] if i < len(plain_chunks) else chunk}
                resp = client.post(url, json=fallback_payload)
            if checked and (not resp.is_success or resp.json().get("ok") is not True):
                return False
    return True if checked else None


def _is_http_url(value: str) -> bool:
    return urlparse(value).scheme.lower() in {"http", "https"}


def _post_telegram_photo(
    bot_token: str,
    chat_id,
    *,
    caption: Optional[str] = None,
    extra_data: Optional[dict] = None,
    files=None,
) -> None:
    """POST sendPhoto, retrying once with a plain-text caption if HTML is rejected."""
    import httpx

    url = f"https://api.telegram.org/bot{bot_token}/sendPhoto"
    data = {"chat_id": chat_id}
    if extra_data:
        data.update(extra_data)
    if caption:
        data["caption"] = markdown_to_telegram_html(caption)[:1024]
        data["parse_mode"] = "HTML"

    post_kwargs = {}
    if files is not None:
        post_kwargs["files"] = files

    with httpx.Client() as client:
        resp = client.post(url, data=dict(data), **post_kwargs)
        if not resp.is_success and caption:
            data["caption"] = caption[:1024]
            data.pop("parse_mode", None)
            resp = client.post(url, data=dict(data), **post_kwargs)
        resp.raise_for_status()


def send_telegram_photo_bytes(
    bot_token: str,
    chat_id,
    filename: str,
    content: bytes,
    caption: Optional[str] = None,
) -> None:
    """Send in-memory image bytes to Telegram with an optional caption."""
    _post_telegram_photo(
        bot_token,
        chat_id,
        caption=caption,
        files={"photo": (filename, content)},
    )


def send_telegram_photo(bot_token: str, chat_id, image_path: str, caption: str = None) -> None:
    """Send a local image file or HTTP(S) image URL to Telegram with an optional caption."""
    import os

    is_url = _is_http_url(image_path)
    if not is_url and not os.path.isfile(image_path):
        raise FileNotFoundError(f"image not found: {image_path}")

    if is_url:
        _post_telegram_photo(bot_token, chat_id, caption=caption, extra_data={"photo": image_path})
        return

    with open(image_path, "rb") as image_file:
        content = image_file.read()
    send_telegram_photo_bytes(
        bot_token,
        chat_id,
        os.path.basename(image_path),
        content,
        caption,
    )


def build_message_path(messages: List, message_id: str) -> List:
    """Traverse parent_id from a given message back to root, returning messages forming the conversation path."""
    msg_map = {}
    for msg in messages:
        if msg.id:
            msg_map[msg.id] = msg

    logger.debug("build_message_path: starting from {}, {} messages in map", message_id, len(msg_map))

    path = []
    visited = set()
    current_id = message_id
    max_steps = 20
    while current_id and current_id in msg_map and len(path) < max_steps:
        if current_id in visited:
            logger.warning("build_message_path: cycle detected at {}, breaking", current_id)
            break
        visited.add(current_id)
        msg = msg_map[current_id]
        path.append(msg)
        logger.debug("build_message_path: {} -> parent {}", current_id, msg.parent_id)
        current_id = msg.parent_id

    path.reverse()
    logger.debug("build_message_path: result path has {} messages", len(path))
    return path
