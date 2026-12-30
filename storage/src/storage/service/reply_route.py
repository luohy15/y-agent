"""Shared `/<tag> /<todo_id> /<chat_id>` inbound routes and outbound prefixes."""

import re
from typing import NamedTuple, Optional

from storage.repository.chat import DEFAULT_MANAGER_IDENTITY
from storage.repository.entity_tag import normalize_tag

_CHAT_ID_RE = re.compile(r"[0-9a-f]{6}")
_TODO_ID_RE = re.compile(r"[0-9]+")
_CHAT_ROUTE_RE = re.compile(r"/([0-9a-f]{6})(?:\s+|$)")
_TYPED_TAG_ROUTE_RE = re.compile(r"tag:([^\s/]+)\s+")
_SLASH_TOKEN_RE = re.compile(r"/([^\s/]+)(?=\s|$)")
_TODO_TOKEN_RE = re.compile(r"/(\d+)(?=\s|$)")
_CHAT_TOKEN_RE = re.compile(r"/([0-9a-f]{6})(?=\s|$)")
_SEPARATOR_RE = re.compile(r"(?:[ \t]*\r?\n)+|[ \t]+")
TODO_TITLE_MAX = 60


def format_todo_title(title) -> str:
    """Normalize a todo title to one line, truncating long titles to fit."""
    if not isinstance(title, str):
        return ""
    normalized = " ".join(title.split())
    if not normalized:
        return ""
    if len(normalized) > TODO_TITLE_MAX:
        return normalized[: TODO_TITLE_MAX - 1].rstrip() + "…"
    return normalized


class InboundRoute(NamedTuple):
    """One parsed inbound route prefix: `kind` is `chat`, `todo`, `tag`, or None."""

    kind: Optional[str]
    ref: Optional[str]
    body: str


def _leading_quote_end(text: str) -> int:
    """Index after a leading `>` blockquote, or 0 when the text has none.

    Blank lines are part of the block only after the first quote line, so the
    blank line between a quote and the typed reply is skipped too.
    """
    offset = 0
    length = len(text)
    consumed_quote = False
    while offset < length:
        newline = text.find("\n", offset)
        line_end = length if newline < 0 else newline
        stripped = text[offset:line_end].strip()
        if stripped.startswith(">"):
            consumed_quote = True
            offset = length if newline < 0 else newline + 1
            continue
        if stripped == "" and consumed_quote:
            offset = length if newline < 0 else newline + 1
            continue
        break
    return offset if consumed_quote else 0


def _consume_separator(text: str, pos: int) -> int:
    """Advance past the whitespace that separates a route token from what follows."""
    if pos >= len(text):
        return pos
    match = _SEPARATOR_RE.match(text, pos)
    return match.end() if match else pos


def split_chat_route(text, skip_leading_quotes=False):
    """Return `(chat_id, body)` when `text` starts with `/<6 hex>`.

    The match is anchored at the start and accepts trailing whitespace or the end
    of the text. With
    `skip_leading_quotes`, leading `>` lines (a quoted prompt the bridge
    prepended) are skipped while looking for that prefix and kept ahead of the
    body. A miss returns `(None, text)`.
    """
    if not isinstance(text, str):
        return None, text
    start = _leading_quote_end(text) if skip_leading_quotes else 0
    head = text[start:]
    match = _CHAT_ROUTE_RE.match(head)
    if not match:
        return None, text
    body = head[match.end():]
    if start:
        body = text[:start] + body
    return match.group(1), body


def split_inbound_route(text, skip_leading_quotes=False):
    """Parse a leading single-token or combined route prefix block.

    The canonical block is optional `/<tag>`, optional `/<todo_id>` and optional
    `/<chat_id>` tokens separated by whitespace (including legacy two-line
    `/<todo_id>` then `/<chat_id>`), each token followed by whitespace or the
    end of the text. The combined block strips every token it recognizes and
    routes by priority `/<chat_id>` > `/<tag>` > `/<todo_id>`. Single-token
    rules are unchanged: a 6-hex chat id wins over an all-decimal todo id, and
    both numeric slash routes win over a tag candidate; `chat` and `todo` are
    ordinary tag words (the old `/chat <id>` and `/todo <id>` keyword forms do
    not route by id). The only typed tag alias is `tag:<tag>`; there are no
    reserved slash tag words (`/tag <message>` routes to the `tag` tag like any
    other `/<tag>`). A tag token is normalized like other tag input (trim,
    lowercase, `_` to `-`) and returned as the ref without vocabulary
    validation. Extra `/...` words in the body stay in the body. With
    `skip_leading_quotes`, leading `>` lines are skipped while looking for the
    prefix and kept ahead of the body. A miss returns `(None, None, text)`.
    """
    if not isinstance(text, str):
        return InboundRoute(None, None, text)
    start = _leading_quote_end(text) if skip_leading_quotes else 0
    head = text[start:]

    typed = _TYPED_TAG_ROUTE_RE.match(head)
    if typed:
        token = normalize_tag(typed.group(1))
        body = head[typed.end():]
        if start:
            body = text[:start] + body
        return InboundRoute("tag", token, body)

    tag_ref = None
    todo_ref = None
    chat_ref = None
    pos = 0
    match = _SLASH_TOKEN_RE.match(head, pos)
    if match:
        raw = match.group(1)
        if not _TODO_ID_RE.fullmatch(raw) and not _CHAT_ID_RE.fullmatch(raw):
            token = normalize_tag(raw)
            if token:
                tag_ref = token
                pos = _consume_separator(head, match.end())
    match = _TODO_TOKEN_RE.match(head, pos)
    if match and not _CHAT_ID_RE.fullmatch(match.group(1)):
        todo_ref = match.group(1)
        pos = _consume_separator(head, match.end())
    match = _CHAT_TOKEN_RE.match(head, pos)
    if match:
        chat_ref = match.group(1)
        pos = _consume_separator(head, match.end())
    if tag_ref is None and todo_ref is None and chat_ref is None:
        return InboundRoute(None, None, text)
    if chat_ref is not None:
        kind, ref = "chat", chat_ref
    elif tag_ref is not None:
        kind, ref = "tag", tag_ref
    else:
        kind, ref = "todo", todo_ref
    body = head[pos:]
    if start:
        body = text[:start] + body
    return InboundRoute(kind, ref, body)


def validate_todo_id(todo_id=None) -> None:
    """Validate an optional source todo id for an outbound route prefix."""
    if todo_id is not None and not (
        isinstance(todo_id, str) and _TODO_ID_RE.fullmatch(todo_id)
    ):
        raise ValueError("todo_id must be all digits")


def _validate_chat_id(chat_id) -> None:
    if not isinstance(chat_id, str) or not _CHAT_ID_RE.fullmatch(chat_id):
        raise ValueError("chat_id must be 6 lowercase hex characters")


def _validate_manager_identity(manager_identity):
    if manager_identity is None:
        return None
    if not isinstance(manager_identity, str) or not manager_identity:
        raise ValueError("manager_identity must be a non-empty string")
    if any(ch.isspace() for ch in manager_identity) or "/" in manager_identity:
        raise ValueError("manager_identity must not contain whitespace or '/'")
    return manager_identity


def _routable_manager_identity(manager_identity):
    """Normalized inbound-routable Manager prefix word, or None."""
    if manager_identity is None:
        return None
    normalized = normalize_tag(manager_identity)
    if not normalized or normalized == DEFAULT_MANAGER_IDENTITY:
        return None
    if _TODO_ID_RE.fullmatch(normalized) or _CHAT_ID_RE.fullmatch(normalized):
        return None
    return normalized


def _strip_outbound_prefixes(
    text: str, todo_id, chat_id, tag_route=None, todo_title_line="",
) -> str:
    """Strip at most one leading prefix token for each supplied tag/todo/chat.

    Any leading order is accepted (canonical single line, legacy todo+chat, or
    legacy two-line). Only the prefix tokens and their separating whitespace
    are removed; leading indentation on the body line after the prefix is
    preserved. When a todo token was stripped, its previously formatted title
    line is stripped too so repeated formatting stays idempotent.
    """
    body = text
    stripped_todo = False
    stripped_chat = False
    stripped_tag = False
    while True:
        if not stripped_tag and tag_route is not None:
            match = re.match(
                rf"/{re.escape(tag_route)}(?:(?:[ \t]*\r?\n)+|[ \t]+|\Z)",
                body,
            )
            if match:
                body = body[match.end():]
                stripped_tag = True
                continue
        if not stripped_todo and todo_id is not None:
            match = re.match(
                rf"/{re.escape(todo_id)}(?:(?:[ \t]*\r?\n)+|[ \t]+|\Z)",
                body,
            )
            if match:
                body = body[match.end():]
                stripped_todo = True
                continue
        if not stripped_chat and chat_id is not None:
            match = re.match(
                rf"/{re.escape(chat_id)}(?:(?:[ \t]*\r?\n)+|[ \t]+|\Z)",
                body,
            )
            if match:
                body = body[match.end():]
                stripped_chat = True
                continue
        break
    if stripped_todo and todo_title_line:
        match = re.match(
            rf"{re.escape(todo_title_line)}(?:(?:[ \t]*\r?\n)+|\Z)",
            body,
        )
        if match:
            body = body[match.end():]
    return body


def format_outbound_route(
    text, *, todo_id=None, chat_id=None, manager_identity=None, todo_title=None,
):
    """Build the canonical `/<tag> /<todo_id> /<chat_id>` prefix block once.

    Every available token is emitted on one space-separated line in fixed order
    `/<tag> /<todo_id> /<chat_id>`; missing or non-routable items are omitted
    without replacing the others. A routable Manager identity (any ordinary tag
    word; the default `@default` sentinel is omitted) is included whenever
    present, including alongside a todo id. A source todo also emits one
    normalized todo title line directly after the
    prefix line, truncated to `TODO_TITLE_MAX` characters. An empty body keeps
    only the prefix/title lines, and matching leading route prefixes
    (canonical, legacy single-line, or legacy two-line) plus a matching title
    line are normalized away so repeated formatting stays idempotent.
    """
    validate_todo_id(todo_id)
    if chat_id is not None:
        _validate_chat_id(chat_id)
    _validate_manager_identity(manager_identity)
    tag_route = _routable_manager_identity(manager_identity)
    title_line = format_todo_title(todo_title) if todo_id is not None else ""
    raw = text if isinstance(text, str) else ""
    if todo_id is None and chat_id is None and tag_route is None:
        return raw
    body = _strip_outbound_prefixes(raw, todo_id, chat_id, tag_route, title_line)
    tokens = []
    if tag_route is not None:
        tokens.append(f"/{tag_route}")
    if todo_id is not None:
        tokens.append(f"/{todo_id}")
    if chat_id is not None:
        tokens.append(f"/{chat_id}")
    prefix = " ".join(tokens)
    head = f"{prefix}\n{title_line}" if title_line else prefix
    if body:
        return f"{head}\n\n{body}"
    return head


def format_chat_route(
    chat_id, text, todo_id=None, manager_identity=None, todo_title=None,
):
    """Prefix `text` with the canonical outbound route block.

    The chat id is validated; a same-id leading route line is normalized to the
    canonical prefix block so a reply can be copied back as an inbound route.
    A routable `manager_identity` is shown alongside `/<chat_id>` (and any
    `/<todo_id>`) instead of replacing it, and a source todo appends its title
    line after the prefix line.
    """
    _validate_chat_id(chat_id)
    return format_outbound_route(
        text,
        todo_id=todo_id,
        chat_id=chat_id,
        manager_identity=manager_identity,
        todo_title=todo_title,
    )
