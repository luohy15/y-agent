"""Shared `/<chat_id>`, `/<todo_id>`, `/<tag>` and `tag:` inbound routes and outbound prefixes."""

import re
from typing import NamedTuple, Optional

from storage.repository.entity_tag import normalize_tag

_CHAT_ID_RE = re.compile(r"[0-9a-f]{6}")
_TODO_ID_RE = re.compile(r"[0-9]+")
_CHAT_ROUTE_RE = re.compile(r"/([0-9a-f]{6})(?:\s+|$)")
_TODO_ROUTE_RE = re.compile(r"/(\d+)(?:\s+|$)")
_TAG_ROUTE_RE = re.compile(r"(?:/tag\s+|/|tag:)(\S+)\s+")
_RESERVED_TAG_KEYWORDS = frozenset({"chat", "todo"})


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
    """Parse `/<chat_id>`, `/<todo_id>`, `/<tag>` or typed `tag:<tag>`.

    A 6-hex chat id wins over an all-decimal todo id, and both numeric slash
    routes win over a tag candidate; `/chat` and `/todo` keyword forms are
    reserved tokens and stay ordinary text instead of becoming tag routes.
    Chat and todo routes accept trailing whitespace or the end of the text
    after their id; a tag prefix requires trailing whitespace after its first
    segment, and a prefix word without it stays ordinary text. A todo route
    strips a directly following chat prefix, on the same line or the next
    line, and routes to the todo leader chat (todo wins). A tag token is
    normalized like other tag input (trim,
    lowercase, `_` to `-`) and returned as the ref without vocabulary
    validation. With `skip_leading_quotes`, leading `>` lines are
    skipped while looking for the prefix and kept ahead of the body. A miss
    returns `(None, None, text)`.
    """
    if not isinstance(text, str):
        return InboundRoute(None, None, text)
    start = _leading_quote_end(text) if skip_leading_quotes else 0
    head = text[start:]
    for kind, pattern in (("chat", _CHAT_ROUTE_RE), ("todo", _TODO_ROUTE_RE)):
        match = pattern.match(head)
        if not match:
            continue
        body = head[match.end():]
        if kind == "todo":
            chat_match = _CHAT_ROUTE_RE.match(body)
            if chat_match:
                body = body[chat_match.end():]
        if start:
            body = text[:start] + body
        return InboundRoute(kind, match.group(1), body)
    match = _TAG_ROUTE_RE.match(head)
    if match:
        token = normalize_tag(match.group(1))
        if token in _RESERVED_TAG_KEYWORDS:
            return InboundRoute(None, None, text)
        body = head[match.end():]
        if start:
            body = text[:start] + body
        return InboundRoute("tag", token, body)
    return InboundRoute(None, None, text)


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
    if not normalized:
        return None
    if normalized in _RESERVED_TAG_KEYWORDS:
        return None
    if _TODO_ID_RE.fullmatch(normalized) or _CHAT_ID_RE.fullmatch(normalized):
        return None
    return normalized


def _strip_outbound_prefixes(text: str, todo_id, chat_id, manager_route=None) -> str:
    """Strip at most one leading route line for each supplied source id.

    Only the prefix line and its separating whitespace are removed; leading
    indentation on the body line after the prefix is preserved.
    """
    body = text
    stripped_todo = False
    stripped_chat = False
    stripped_manager = False
    while True:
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
        if not stripped_manager and manager_route is not None:
            match = re.match(
                rf"/{re.escape(manager_route)}(?:(?:[ \t]*\r?\n)+|[ \t]+|\Z)",
                body,
            )
            if match:
                body = body[match.end():]
                stripped_manager = True
                continue
        break
    return body


def format_outbound_route(text, *, todo_id=None, chat_id=None, manager_identity=None):
    """Build the canonical outbound prefix block once, then a blank line and body.

    A source todo yields `/<todo_id>` first; a source chat yields `/<chat_id>`;
    both together share one line separated by a space (`/<todo_id> /<chat_id>`).
    Without a source todo, a routable Manager identity (`general` or a tag word)
    yields `/<manager_identity>` in place of `/<chat_id>`. An empty body keeps
    only the prefix line, and matching leading route prefixes (single-line or
    legacy two-line) are normalized away so repeated formatting stays
    idempotent.
    """
    validate_todo_id(todo_id)
    if chat_id is not None:
        _validate_chat_id(chat_id)
    _validate_manager_identity(manager_identity)
    manager_route = None
    if todo_id is None:
        manager_route = _routable_manager_identity(manager_identity)
    raw = text if isinstance(text, str) else ""
    if todo_id is None and chat_id is None and manager_route is None:
        return raw
    body = _strip_outbound_prefixes(raw, todo_id, chat_id, manager_route)
    if manager_route is not None:
        prefix = f"/{manager_route}"
    else:
        lines = []
        if todo_id is not None:
            lines.append(f"/{todo_id}")
        if chat_id is not None:
            lines.append(f"/{chat_id}")
        prefix = " ".join(lines)
    if body:
        return f"{prefix}\n\n{body}"
    return prefix


def format_chat_route(chat_id, text, todo_id=None, manager_identity=None):
    """Prefix `text` with the canonical outbound route block.

    The chat id is validated; a same-id leading route line is normalized to the
    canonical prefix block so a reply can be copied back as an inbound route.
    A routable `manager_identity` replaces `/<chat_id>` when there is no source
    todo.
    """
    _validate_chat_id(chat_id)
    return format_outbound_route(
        text, todo_id=todo_id, chat_id=chat_id, manager_identity=manager_identity,
    )
