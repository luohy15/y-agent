"""Owner-scoped reference adapters for the chat composer picker (todo 5011).

Host-owned tag carriers (todo, chat, note, ...) are searched over their own
owner-scoped rows and answered as `{items: [{id, title}], total}`. Declared
module carriers are forwarded to the published module's
`POST /tag-carriers/<type>/search` JSON route; any failure degrades to an empty
result so a broken module never breaks the picker.

Existence checks reuse the same owner-scoped lookups. Module carriers use the
existing `POST /tag-carriers/<type>/resolve` route (the carrier contract that
predates search), so no extra module route is required for verification.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union
from urllib.parse import unquote

from sqlalchemy import func, or_

from storage.crypto.orm import open_projected
from storage.crypto.query import active
from storage.database.base import get_db
from storage.entity.calendar_event import CalendarEventEntity
from storage.entity.chat import ChatEntity
from storage.entity.email import EmailEntity
from storage.entity.entity import EntityEntity
from storage.entity.link import LinkActivityEntity, LinkEntity
from storage.entity.note import NoteEntity
from storage.entity.reminder import ReminderEntity
from storage.entity.routine import RoutineEntity
from storage.entity.rss_feed import RssFeedEntity
from storage.entity.todo import TodoEntity
from storage.service.module_carrier import declared_carriers, declared_carriers_with_labels

# Stable display order for the host's ten taggable entity types.
HOST_REFERENCE_TYPES: Tuple[str, ...] = (
    "todo",
    "chat",
    "note",
    "calendar_event",
    "link",
    "entity",
    "reminder",
    "routine",
    "email",
    "rss_feed",
)

MAX_SEARCH_LIMIT = 6
MODULE_ID_MAX = 128


def _needle(query: Optional[str]) -> str:
    return (query or "").strip() if isinstance(query, str) else ""


def _matches(needle: str, *values: Any) -> bool:
    if not needle:
        return True
    lower = needle.lower()
    for value in values:
        if value is not None and lower in str(value).lower():
            return True
    return False


def _rank(needle: str, item_id: str, title: str) -> int:
    if not needle:
        return 0
    lower = needle.lower()
    ident = (item_id or "").lower()
    text = (title or "").lower()
    if ident == lower or text == lower:
        return 0
    if ident.startswith(lower) or text.startswith(lower):
        return 1
    return 2


def _finish(candidates: List[Tuple[Dict[str, str], Optional[int]]], needle: str, limit: int) -> Dict[str, Any]:
    ordered = sorted(
        candidates,
        key=lambda entry: (_rank(needle, entry[0]["id"], entry[0]["title"]), -(entry[1] or 0)),
    )
    return {"items": [entry[0] for entry in ordered[:limit]], "total": len(ordered)}


def _item(item_id: str, title: Optional[str]) -> Dict[str, str]:
    return {"id": str(item_id), "title": (title or "").strip() or str(item_id)}


def _clamp_limit(limit: Any) -> int:
    try:
        value = int(limit)
    except (TypeError, ValueError):
        value = MAX_SEARCH_LIMIT
    return max(1, min(value, MAX_SEARCH_LIMIT))


def _carrier_map(user_id: int) -> Dict[str, str]:
    with get_db() as session:
        return declared_carriers(session, user_id, enabled_only=True)


def _carrier_info_map(user_id: int) -> Dict[str, Dict[str, Any]]:
    with get_db() as session:
        return declared_carriers_with_labels(session, user_id, enabled_only=True)


def _search_module(user_id: int, entity_type: str, slug: str, needle: str, limit: int) -> Dict[str, Any]:
    from agent.module_host import published_module_json

    try:
        payload = published_module_json(
            user_id,
            slug,
            "POST",
            f"/tag-carriers/{entity_type}/search",
            body={"query": needle, "limit": limit},
        )
    except Exception:
        return {"items": [], "total": 0}
    raw_items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(raw_items, list):
        return {"items": [], "total": 0}
    items: List[Dict[str, str]] = []
    seen = set()
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        ident = raw.get("id")
        title = raw.get("title")
        if not isinstance(ident, str) or not ident or ident in seen:
            continue
        if not isinstance(title, str) or not title.strip():
            continue
        seen.add(ident)
        items.append(_item(ident.strip()[:MODULE_ID_MAX], title.strip()[:200]))
        if len(items) >= limit:
            break
    return {"items": items, "total": len(items)}


def list_types(user_id: int) -> List[Dict[str, Any]]:
    carriers = _carrier_info_map(user_id)
    result: List[Dict[str, Any]] = [
        {
            "entity_type": entity_type,
            "source": "host",
            "module": None,
            "label": None,
            "label_zhs": None,
        }
        for entity_type in HOST_REFERENCE_TYPES
    ]
    for entity_type in sorted(carriers):
        info = carriers[entity_type]
        result.append({
            "entity_type": entity_type,
            "source": "module",
            "module": info["slug"],
            "label": info["label"],
            "label_zhs": info["label_zhs"],
        })
    return result


def search(user_id: int, entity_type: str, query: str = "", limit: int = MAX_SEARCH_LIMIT) -> Dict[str, Any]:
    if not isinstance(entity_type, str) or not entity_type:
        return {"items": [], "total": 0}
    needle = _needle(query)
    bounded = _clamp_limit(limit)
    if entity_type in HOST_REFERENCE_TYPES:
        with get_db() as session:
            adapter = _HOST_SEARCHERS.get(entity_type)
            if adapter is None:
                return {"items": [], "total": 0}
            return adapter(session, user_id, needle, bounded)
    carriers = _carrier_map(user_id)
    slug = carriers.get(entity_type)
    if not slug:
        return {"items": [], "total": 0}
    return _search_module(user_id, entity_type, slug, needle, bounded)


# --- host search adapters ---------------------------------------------------


def _search_todos(session, user_id: int, needle: str, limit: int) -> Dict[str, Any]:
    from sqlalchemy.orm import defer

    query = (
        session.query(TodoEntity)
        .options(defer(TodoEntity.history))
        .filter(TodoEntity.user_id == user_id)
    )
    encrypted = active(session, user_id)
    if needle and not encrypted:
        pattern = f"%{needle}%"
        query = query.filter(or_(
            TodoEntity.name.ilike(pattern),
            TodoEntity.todo_id.ilike(pattern),
            TodoEntity.global_id.ilike(pattern),
            TodoEntity.status.ilike(pattern),
            TodoEntity.desc.ilike(pattern),
        ))
    candidates = []
    for row in query.all():
        if needle and encrypted and not _matches(
            needle, row.todo_id, row.global_id, row.name, row.status, row.desc,
        ):
            continue
        candidates.append((_item(row.todo_id, row.name), row.updated_at_unix))
    return _finish(candidates, needle, limit)


def _search_notes(session, user_id: int, needle: str, limit: int) -> Dict[str, Any]:
    rows = session.query(NoteEntity).filter(
        NoteEntity.user_id == user_id,
        NoteEntity.deleted_at.is_(None),
    ).all()
    candidates = []
    for row in rows:
        front_matter = row.front_matter if isinstance(row.front_matter, dict) else {}
        front_title = front_matter.get("title") if isinstance(front_matter.get("title"), str) else ""
        if needle and not _matches(needle, row.note_id, row.content_key, front_title):
            continue
        candidates.append((_item(row.note_id, front_title or row.content_key), row.updated_at_unix))
    return _finish(candidates, needle, limit)


def _search_entities(session, user_id: int, needle: str, limit: int) -> Dict[str, Any]:
    query = session.query(EntityEntity).filter(EntityEntity.user_id == user_id)
    encrypted = active(session, user_id)
    if needle and not encrypted:
        pattern = f"%{needle}%"
        query = query.filter(or_(
            EntityEntity.entity_id.ilike(pattern),
            EntityEntity.name.ilike(pattern),
            EntityEntity.type.ilike(pattern),
        ))
    candidates = []
    for row in query.all():
        if needle and encrypted and not _matches(
            needle, row.entity_id, row.name, row.type,
        ):
            continue
        candidates.append((_item(row.entity_id, row.name), row.updated_at_unix))
    return _finish(candidates, needle, limit)


def _search_chats(session, user_id: int, needle: str, limit: int) -> Dict[str, Any]:
    from sqlalchemy import func

    encrypted = active(session, user_id)
    # Keep search_text out of the projection so it is only an indexable SQL
    # predicate, never detoasted into Python (todo 5013).
    query = session.query(
        ChatEntity.chat_id,
        ChatEntity.title,
        ChatEntity.enc_version,
        ChatEntity.updated_at_unix,
    ).filter(ChatEntity.user_id == user_id)

    def chat_item(chat_id, title, enc_version):
        opened = open_projected(
            session, user_id=user_id, table="chat", column="title",
            public_id=chat_id, enc_version=enc_version, value=title,
        )
        return _item(chat_id, opened)

    if not needle:
        total = session.query(func.count(ChatEntity.id)).filter(
            ChatEntity.user_id == user_id,
        ).scalar() or 0
        rows = query.order_by(
            ChatEntity.updated_at_unix.desc(),
            ChatEntity.id.desc(),
        ).limit(limit).all()
        items = [chat_item(chat_id, title, enc_version) for chat_id, title, enc_version, _ in rows]
        return {"items": items, "total": total}

    # Exact chat_id lookup first (todo 4980/5013): the (user_id, chat_id)
    # unique index resolves a hex id instantly, matching /api/chat/list.
    exact = query.filter(ChatEntity.chat_id == needle).first()
    if exact is not None:
        chat_id, title, enc_version, _ = exact
        return {"items": [chat_item(chat_id, title, enc_version)], "total": 1}

    if not encrypted:
        # Case-insensitive substring search over the pg_bigm GIN expression
        # indexes (migration 4688): pg_bigm serves LIKE, not ILIKE. Patterns
        # shorter than 2 characters have no pg_bigm index entries, so they
        # check only title (plus the exact chat_id branch).
        pattern = f"%{needle.lower()}%"
        filters = [
            func.lower(ChatEntity.title).like(pattern),
            ChatEntity.chat_id == needle,
        ]
        if len(needle) >= 2:
            filters.append(func.lower(ChatEntity.search_text).like(pattern))
        query = query.filter(or_(*filters))

    candidates = []
    for chat_id, title, enc_version, updated_at_unix in query.all():
        opened = open_projected(
            session, user_id=user_id, table="chat", column="title",
            public_id=chat_id, enc_version=enc_version, value=title,
        )
        if encrypted and not _matches(needle, chat_id, opened):
            continue
        candidates.append((_item(chat_id, opened), updated_at_unix))
    return _finish(candidates, needle, limit)


def _search_calendar_events(session, user_id: int, needle: str, limit: int) -> Dict[str, Any]:
    query = session.query(CalendarEventEntity).filter(
        CalendarEventEntity.user_id == user_id,
        CalendarEventEntity.deleted_at.is_(None),
    )
    encrypted = active(session, user_id)
    if needle and not encrypted:
        pattern = f"%{needle}%"
        query = query.filter(or_(
            CalendarEventEntity.event_id.ilike(pattern),
            CalendarEventEntity.summary.ilike(pattern),
            CalendarEventEntity.description.ilike(pattern),
            CalendarEventEntity.start_time.ilike(pattern),
        ))
    candidates = []
    for row in query.all():
        if needle and encrypted and not _matches(
            needle, row.event_id, row.summary, row.description, row.start_time,
        ):
            continue
        candidates.append((_item(row.event_id, row.summary), row.updated_at_unix))
    return _finish(candidates, needle, limit)


def _search_reminders(session, user_id: int, needle: str, limit: int) -> Dict[str, Any]:
    query = session.query(ReminderEntity).filter(ReminderEntity.user_id == user_id)
    encrypted = active(session, user_id)
    if needle and not encrypted:
        pattern = f"%{needle}%"
        query = query.filter(or_(
            ReminderEntity.reminder_id.ilike(pattern),
            ReminderEntity.title.ilike(pattern),
            ReminderEntity.description.ilike(pattern),
        ))
    candidates = []
    for row in query.all():
        if needle and encrypted and not _matches(
            needle, row.reminder_id, row.title, row.description,
        ):
            continue
        candidates.append((_item(row.reminder_id, row.title), row.updated_at_unix))
    return _finish(candidates, needle, limit)


def _search_routines(session, user_id: int, needle: str, limit: int) -> Dict[str, Any]:
    query = session.query(RoutineEntity).filter(RoutineEntity.user_id == user_id)
    encrypted = active(session, user_id)
    if needle and not encrypted:
        pattern = f"%{needle}%"
        query = query.filter(or_(
            RoutineEntity.routine_id.ilike(pattern),
            RoutineEntity.name.ilike(pattern),
            RoutineEntity.description.ilike(pattern),
        ))
    candidates = []
    for row in query.all():
        if needle and encrypted and not _matches(
            needle, row.routine_id, row.name, row.description,
        ):
            continue
        candidates.append((_item(row.routine_id, row.name), row.updated_at_unix))
    return _finish(candidates, needle, limit)


def _search_links(session, user_id: int, needle: str, limit: int) -> Dict[str, Any]:
    query = (
        session.query(LinkActivityEntity, LinkEntity)
        .join(LinkEntity, LinkActivityEntity.link_id == LinkEntity.id)
        .filter(LinkActivityEntity.user_id == user_id)
    )
    encrypted = active(session, user_id)
    if needle and not encrypted:
        pattern = f"%{needle}%"
        query = query.filter(or_(
            LinkActivityEntity.activity_id.ilike(pattern),
            LinkActivityEntity.title.ilike(pattern),
            LinkActivityEntity.url.ilike(pattern),
            LinkEntity.link_id.ilike(pattern),
            LinkEntity.title.ilike(pattern),
            LinkEntity.base_url.ilike(pattern),
        ))
    candidates = []
    for activity, link_row in query.all():
        title = activity.title or link_row.title
        url = activity.url or link_row.base_url
        if needle and encrypted and not _matches(
            needle, activity.activity_id, link_row.link_id, title, url, link_row.base_url,
        ):
            continue
        candidates.append((_item(activity.activity_id, title or url), activity.timestamp))
    return _finish(candidates, needle, limit)


def _search_email_threads(session, user_id: int, needle: str, limit: int) -> Dict[str, Any]:
    query = session.query(
        EmailEntity.email_id,
        EmailEntity.thread_id,
        EmailEntity.subject,
        EmailEntity.from_addr,
        EmailEntity.date,
        EmailEntity.enc_version,
    ).filter(EmailEntity.user_id == user_id)
    encrypted = active(session, user_id)
    if needle and not encrypted:
        pattern = f"%{needle}%"
        query = query.filter(or_(
            EmailEntity.email_id.ilike(pattern),
            EmailEntity.thread_id.ilike(pattern),
            EmailEntity.subject.ilike(pattern),
            EmailEntity.from_addr.ilike(pattern),
        ))
    threads: Dict[str, Dict[str, Any]] = {}
    for email_id, thread_id, subject, from_addr, date, enc_version in query.all():
        opened_subject = open_projected(
            session, user_id=user_id, table="email", column="subject",
            public_id=email_id, enc_version=enc_version, value=subject,
        )
        opened_from = open_projected(
            session, user_id=user_id, table="email", column="from_addr",
            public_id=email_id, enc_version=enc_version, value=from_addr,
        )
        key = thread_id or email_id
        if needle and encrypted and not _matches(
            needle, email_id, key, opened_subject, opened_from,
        ):
            continue
        rank_date = date or 0
        title = opened_subject or opened_from or key
        existing = threads.get(key)
        if existing is None or rank_date > existing["date"]:
            threads[key] = {"id": key, "title": title, "date": rank_date}
    candidates = [(_item(entry["id"], entry["title"]), entry["date"]) for entry in threads.values()]
    return _finish(candidates, needle, limit)


def _search_rss_feeds(session, user_id: int, needle: str, limit: int) -> Dict[str, Any]:
    query = session.query(RssFeedEntity).filter(
        RssFeedEntity.user_id == user_id,
        RssFeedEntity.deleted_at.is_(None),
    )
    encrypted = active(session, user_id)
    if needle and not encrypted:
        pattern = f"%{needle}%"
        query = query.filter(or_(
            RssFeedEntity.rss_feed_id.ilike(pattern),
            RssFeedEntity.title.ilike(pattern),
            RssFeedEntity.url.ilike(pattern),
        ))
    candidates = []
    for row in query.all():
        if needle and encrypted and not _matches(
            needle, row.rss_feed_id, row.title, row.url,
        ):
            continue
        candidates.append((_item(row.rss_feed_id, row.title or row.url), row.last_item_ts))
    return _finish(candidates, needle, limit)


_HOST_SEARCHERS = {
    "todo": _search_todos,
    "chat": _search_chats,
    "note": _search_notes,
    "calendar_event": _search_calendar_events,
    "link": _search_links,
    "entity": _search_entities,
    "reminder": _search_reminders,
    "routine": _search_routines,
    "email": _search_email_threads,
    "rss_feed": _search_rss_feeds,
}


# --- existence --------------------------------------------------------------


MAX_REFERENCE_CANDIDATES = 200
MODULE_RESOLVE_CHUNK = 200


def _module_carrier_resolve_batch(user_id: int, entity_type: str, slug: str, ids: List[str]) -> set:
    from agent.module_host import published_module_json

    found: set = set()
    unique = list(dict.fromkeys(ids))
    for offset in range(0, len(unique), MODULE_RESOLVE_CHUNK):
        chunk = unique[offset:offset + MODULE_RESOLVE_CHUNK]
        try:
            payload = published_module_json(
                user_id,
                slug,
                "POST",
                f"/tag-carriers/{entity_type}/resolve",
                body={"ids": chunk},
            )
        except Exception:
            continue
        items = payload.get("items") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            continue
        chunk_set = set(chunk)
        for item in items:
            if not isinstance(item, dict):
                continue
            ident = item.get("id")
            title = item.get("title")
            if isinstance(ident, str) and ident in chunk_set and isinstance(title, str) and title.strip():
                found.add(ident)
    return found


def _batch_note_file_exists(user_id: int, keys: List[str]) -> set:
    import asyncio

    from api.note_file_meta import batch_note_meta

    unique = list(dict.fromkeys(key for key in keys if isinstance(key, str) and key))
    if not unique:
        return set()
    try:
        metas = asyncio.run(batch_note_meta(user_id, unique))
    except Exception:
        return set()
    return {
        key
        for key, meta in metas.items()
        if meta.get("exists") is True and meta.get("kind") == "file"
    }


def _is_note_file_candidate(user_id: int, ident: str) -> bool:
    return (
        is_note_root_file_path(ident)
        or is_asset_file_path(ident)
        or is_under_live_note_directory(user_id, ident)
    )


# Filesystem-backed note roots; keep aligned with the note module BROWSE_ROOTS.
NOTE_FILE_ROOTS: Tuple[str, ...] = ("pages", "journals", "finance/tickers")
ASSET_FILE_ROOT = "assets"
NOTE_PATH_MAX_LENGTH = 256
NOTE_PATH_FORBIDDEN = frozenset('\\?#:*"<>|')


def _valid_note_path_text(text: str) -> bool:
    if not text or len(text) > NOTE_PATH_MAX_LENGTH or "/" not in text:
        return False
    if text.startswith("/") or text.endswith("/") or "//" in text:
        return False
    for char in text:
        if char.isspace() or ord(char) < 0x20 or ord(char) == 0x7F or char in NOTE_PATH_FORBIDDEN:
            return False
    return all(segment not in ("", ".", "..") for segment in text.split("/"))


def is_note_root_file_path(value: Any) -> bool:
    """True when value is an immediate regular-file path under a note root."""
    text = value.strip() if isinstance(value, str) else ""
    if not _valid_note_path_text(text):
        return False
    for root in NOTE_FILE_ROOTS:
        prefix = f"{root}/"
        if text.startswith(prefix):
            return "/" not in text[len(prefix):]
    return False


def is_asset_file_path(value: Any) -> bool:
    """True when value is a file-shaped path under the workspace assets root,
    i.e. the final segment carries a `.` (todo 5028)."""
    text = value.strip() if isinstance(value, str) else ""
    if not _valid_note_path_text(text):
        return False
    prefix = f"{ASSET_FILE_ROOT}/"
    if not text.startswith(prefix):
        return False
    return "." in text.rsplit("/", 1)[-1]


def is_note_path_candidate(value: Any) -> bool:
    """Note content_key path candidate: a home-relative `.md` path, an
    immediate file under one of the filesystem-backed note roots, or a
    file-shaped path under the workspace assets root."""
    text = value.strip() if isinstance(value, str) else ""
    if not _valid_note_path_text(text):
        return False
    return (
        text.lower().endswith(".md")
        or is_note_root_file_path(text)
        or is_asset_file_path(text)
    )


def note_directory_prefixes(content_key: Any) -> List[str]:
    """Ancestor directory content_keys of a relative note path."""
    text = content_key.strip() if isinstance(content_key, str) else ""
    if not _valid_note_path_text(text):
        return []
    parts = text.split("/")
    return ["/".join(parts[:index]) for index in range(1, len(parts))]


def is_under_live_note_directory(user_id: int, content_key: Any) -> bool:
    """True when a live owner note row is an ancestor directory of the path."""
    text = content_key.strip() if isinstance(content_key, str) else ""
    if not is_note_path_candidate(text):
        return False
    prefixes = note_directory_prefixes(text)
    if not prefixes:
        return False
    with get_db() as session:
        return session.query(NoteEntity.id).filter(
            NoteEntity.user_id == user_id,
            NoteEntity.deleted_at.is_(None),
            NoteEntity.content_key.in_(prefixes),
        ).first() is not None


def note_content_key(user_id: int, note_id: str) -> Optional[str]:
    """Resolve a live owner note's content_key for host note navigation.

    Accepts either a note id or a note content_key path.
    """
    ident = note_id.strip() if isinstance(note_id, str) else ""
    if not ident:
        return None
    with get_db() as session:
        row = session.query(NoteEntity.content_key).filter(
            NoteEntity.user_id == user_id,
            NoteEntity.deleted_at.is_(None),
            or_(NoteEntity.note_id == ident, NoteEntity.content_key == ident),
        ).first()
        if not row or not isinstance(row[0], str) or not row[0].strip():
            return None
        return row[0].strip()


# --- reference extraction ---------------------------------------------------

_ENTITY_TYPE_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_CHAT_ID_RE = re.compile(r"^[0-9a-f]{6}$")
_HOST_ID_OR_HEX_RE = re.compile(r"^(?:[0-9]+|[0-9a-f]{6})$")
_ID_TOKEN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._~%/-]*[A-Za-z0-9_~%])?$")
_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200d\ufeff]")
_TRAILING_PUNCT_RE = re.compile(r"[.,;:!?]+$")
_PROSE_TRAILING_PUNCT_RE = re.compile(r"[.,;:!?)\]}>'\"]+$")
_PROSE_PATH_BOUNDARY_RE = re.compile(r"[A-Za-z0-9._~%/\-:@=&?#]")
_DOMAIN_LIKE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")
_CONTROL_CHAR_RE = re.compile(r"[\u0000-\u001f\u007f]")
_WORKSPACE_HOME = "/Users/roy/luohy15"
_NON_ENTITY_SCHEMES = frozenset({
    "http", "https", "mailto", "tel", "file", "cite", "data", "ftp", "ftps",
    "javascript", "blob", "about", "ws", "wss", "ssh",
})
_TYPE_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "todo": ("todo", "待办"),
    "chat": ("chat id", "chat_id", "chat", "会话"),
    "note": ("note", "笔记"),
    "entity": ("entity", "知识库实体", "实体"),
    "calendar_event": ("calendar_event", "calendar", "日历事件", "日历"),
    "link": ("link", "链接"),
    "reminder": ("reminder", "提醒"),
    "routine": ("routine", "例行任务", "例行"),
    "email": ("email", "邮件"),
    "rss_feed": ("rss_feed", "rss", "订阅源"),
}
_NOTE_PROSE_SEGMENT = r"(?:[^\W_]|[._~%\-])"
_NOTE_PROSE_PATH_RE = re.compile(
    rf"/Users/roy/luohy15/{_NOTE_PROSE_SEGMENT}+(?:/{_NOTE_PROSE_SEGMENT}+)*"
    rf"|(?:[A-Za-z0-9._~%\-]+/)+{_NOTE_PROSE_SEGMENT}+",
    re.UNICODE,
)
_FENCED_CODE_RE = re.compile(r"```[\s\S]*?```|~~~[\s\S]*?~~~|```[\s\S]*\Z|~~~[\s\S]*\Z")
_MARKDOWN_TOKEN_RE = re.compile(
    r"\[((?:\\.|[^\]\\])*)\]\(([a-z][a-z0-9_]{0,31}):\/\/([^)\s]+)\)|`([^`\n]+)`"
)


def _note_path_text(value: Any) -> str:
    return _ZERO_WIDTH_RE.sub("", value).strip() if isinstance(value, str) else ""


def _note_content_key_from_path(value: Any) -> Optional[str]:
    text = _note_path_text(value)
    if not text:
        return None
    relative = text
    if text.startswith(f"{_WORKSPACE_HOME}/"):
        relative = text[len(_WORKSPACE_HOME) + 1:]
    elif text.startswith("/"):
        return None
    if not _valid_note_path_text(relative):
        return None
    first_segment = relative.split("/")[0]
    if _DOMAIN_LIKE_SEGMENT_RE.match(first_segment):
        return None
    if (
        relative.lower().endswith(".md")
        or is_note_root_file_path(relative)
        or is_asset_file_path(relative)
    ):
        return relative
    return None


def _valid_entity_id(ident: str) -> Optional[str]:
    if not ident or len(ident) > 256:
        return None
    if _CONTROL_CHAR_RE.search(ident):
        return None
    return ident


def _keyword_table(extra_types: Iterable[str]) -> Tuple[str, Dict[str, str]]:
    types: Dict[str, str] = {}
    for entity_type, keywords in _TYPE_KEYWORDS.items():
        for keyword in keywords:
            types[keyword.lower()] = entity_type
    for entity_type in extra_types or ():
        if not isinstance(entity_type, str) or not _ENTITY_TYPE_RE.match(entity_type):
            continue
        if entity_type not in types:
            types[entity_type] = entity_type
    keywords = sorted(types.keys(), key=len, reverse=True)
    pattern = "|".join(re.escape(keyword) for keyword in keywords)
    return pattern, types


def _is_id_shaped(token: str, entity_type: str) -> bool:
    if not _ID_TOKEN_RE.match(token):
        return False
    if entity_type == "chat":
        return _CHAT_ID_RE.match(token) is not None
    if entity_type == "todo":
        return _HOST_ID_OR_HEX_RE.match(token) is not None
    if entity_type in HOST_REFERENCE_TYPES:
        return _CHAT_ID_RE.match(token) is not None
    return _CHAT_ID_RE.match(token) is not None or (
        any(char.isdigit() for char in token) and len(token) >= 4
    )


def _usable_reference(
    entity_type: str,
    token: str,
    explicit: bool,
) -> Optional[Tuple[str, str]]:
    ident = _valid_entity_id(token)
    if not ident:
        return None
    if entity_type == "chat":
        return (entity_type, ident) if _CHAT_ID_RE.match(ident) else None
    if entity_type in HOST_REFERENCE_TYPES:
        if entity_type == "todo":
            return (entity_type, ident) if _HOST_ID_OR_HEX_RE.match(ident) else None
        return (entity_type, ident) if _CHAT_ID_RE.match(ident) else None
    if not _ID_TOKEN_RE.match(ident):
        return None
    return (entity_type, ident) if explicit or _is_id_shaped(ident, entity_type) else None


def _entity_reference_from_inline_code(
    raw: str,
    extra_types: Iterable[str],
) -> Optional[Tuple[str, str]]:
    text = _ZERO_WIDTH_RE.sub("", raw).strip() if isinstance(raw, str) else ""
    if not text:
        return None
    if text.startswith("#") and _CHAT_ID_RE.match(text[1:]):
        return ("chat", text[1:])
    if _CHAT_ID_RE.match(text):
        return ("chat", text)
    content_key = _note_content_key_from_path(text)
    if content_key:
        return ("note", content_key)
    pattern, types = _keyword_table(extra_types)
    if not pattern:
        return None
    typed = re.match(
        rf"^({pattern})\s*(?::\/\/|[:：#])\s*([A-Za-z0-9][A-Za-z0-9._~%/-]*)$",
        text,
        re.IGNORECASE,
    )
    if typed:
        entity_type = types.get(typed.group(1).lower())
        if not entity_type:
            return None
        reference = _usable_reference(entity_type, typed.group(2), True)
        if reference:
            return reference
        if entity_type == "note":
            typed_key = _note_content_key_from_path(typed.group(2))
            if typed_key:
                return (entity_type, typed_key)
        return None
    spaced = re.match(
        rf"^({pattern})\s+([A-Za-z0-9][A-Za-z0-9._~%/-]*)$",
        text,
        re.IGNORECASE,
    )
    if spaced:
        entity_type = types.get(spaced.group(1).lower())
        if not entity_type:
            return None
        reference = _usable_reference(entity_type, spaced.group(2), False)
        if reference:
            return reference
        if entity_type == "note":
            spaced_key = _note_content_key_from_path(spaced.group(2))
            if spaced_key:
                return (entity_type, spaced_key)
        return None
    return None


def _parse_entity_href(href: str) -> Optional[Tuple[str, str]]:
    match = re.match(r"^([a-z][a-z0-9_]{0,31}):\/\/(.+)$", href)
    if not match or match.group(1) in _NON_ENTITY_SCHEMES:
        return None
    ident = _valid_entity_id(unquote(match.group(2)))
    return (match.group(1), ident) if ident else None


def _split_prose_references(
    value: str,
    extra_types: Iterable[str],
) -> List[Tuple[str, str]]:
    pattern, types = _keyword_table(extra_types)
    matches: List[Tuple[int, int, str, str]] = []
    if pattern:
        typed_re = re.compile(
            rf"(^|[^A-Za-z0-9_])({pattern})(\s*#\s*|\s*[:：]\s*|\s+)"
            rf"([A-Za-z0-9][A-Za-z0-9._~%/-]*)",
            re.IGNORECASE,
        )
        for match in typed_re.finditer(value):
            keyword = match.group(2)
            separator = match.group(3)
            raw_id = _TRAILING_PUNCT_RE.sub("", match.group(4))
            entity_type = types.get(keyword.lower())
            if not entity_type or not raw_id:
                continue
            explicit = any(char in separator for char in "#:：")
            reference = _usable_reference(entity_type, raw_id, explicit)
            if not reference:
                continue
            start = match.start(2)
            end = start + len(keyword) + len(separator) + len(raw_id)
            matches.append((start, end, reference[0], reference[1]))
    for match in _NOTE_PROSE_PATH_RE.finditer(value):
        raw = match.group(0)
        start = match.start()
        prev = value[start - 1] if start > 0 else ""
        if prev and _PROSE_PATH_BOUNDARY_RE.match(prev):
            continue
        trimmed = _PROSE_TRAILING_PUNCT_RE.sub("", raw)
        if not trimmed:
            continue
        end = start + len(trimmed)
        if end < len(value) and value[end] == "/":
            continue
        token_start = start
        while token_start > 0 and not value[token_start - 1].isspace():
            token_start -= 1
        prefix = value[token_start:start]
        if "://" in prefix or re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:$", prefix):
            continue
        content_key = _note_content_key_from_path(trimmed)
        if not content_key:
            continue
        matches.append((start, end, "note", content_key))
    matches.sort(key=lambda entry: (entry[0], -entry[1]))
    references: List[Tuple[str, str]] = []
    cursor = 0
    for start, end, entity_type, ident in matches:
        if start < cursor:
            continue
        references.append((entity_type, ident))
        cursor = end
    return references


def extract_message_references(
    text: Any,
    extra_types: Iterable[str] = (),
) -> List[str]:
    """Extract canonical `entity_type:id` reference keys from chat text.

    Mirrors the web entity-link rules: Markdown entity links, inline-code
    references and typed prose / note-path references. Fenced code, URLs and
    bare `#id` text are excluded. Deduplicated in first-seen order, capped at
    200 candidates.
    """
    if not isinstance(text, str) or not text:
        return []
    body = _FENCED_CODE_RE.sub("\n", text)
    references: List[Tuple[str, str]] = []

    def push_text(segment: str) -> None:
        if segment:
            references.extend(_split_prose_references(segment, extra_types))

    cursor = 0
    for match in _MARKDOWN_TOKEN_RE.finditer(body):
        index = match.start()
        if index > cursor:
            push_text(body[cursor:index])
        if match.group(2):
            reference = _parse_entity_href(f"{match.group(2)}://{match.group(3)}")
            if reference:
                references.append(reference)
        elif match.group(4) is not None:
            reference = _entity_reference_from_inline_code(match.group(4), extra_types)
            if reference:
                references.append(reference)
        cursor = match.end()
    if cursor < len(body):
        push_text(body[cursor:])
    result: List[str] = []
    seen: set = set()
    for entity_type, ident in references:
        key = f"{entity_type}:{ident}"
        if key in seen:
            continue
        seen.add(key)
        result.append(key)
        if len(result) >= MAX_REFERENCE_CANDIDATES:
            break
    return result


# --- batch resolution -------------------------------------------------------


def _resolve_host_groups(
    session,
    user_id: int,
    grouped: Dict[str, List[str]],
) -> Dict[str, bool]:
    resolved: Dict[str, bool] = {
        f"{entity_type}:{ident}": False
        for entity_type, ids in grouped.items()
        for ident in ids
    }

    def mark(entity_type: str, ids: List[str], found: set) -> None:
        for ident in ids:
            if ident in found:
                resolved[f"{entity_type}:{ident}"] = True

    for entity_type, ids in grouped.items():
        id_set = set(ids)
        if entity_type == "todo":
            rows = session.query(TodoEntity.todo_id, TodoEntity.global_id).filter(
                TodoEntity.user_id == user_id,
                or_(TodoEntity.todo_id.in_(ids), TodoEntity.global_id.in_(ids)),
            ).all()
            found = {value for row in rows for value in row if value in id_set}
        elif entity_type == "chat":
            rows = session.query(ChatEntity.chat_id).filter(
                ChatEntity.user_id == user_id,
                ChatEntity.chat_id.in_(ids),
            ).all()
            found = {row[0] for row in rows}
        elif entity_type == "note":
            rows = session.query(NoteEntity.note_id, NoteEntity.content_key).filter(
                NoteEntity.user_id == user_id,
                NoteEntity.deleted_at.is_(None),
                or_(NoteEntity.note_id.in_(ids), NoteEntity.content_key.in_(ids)),
            ).all()
            found = {value for row in rows for value in row if value in id_set}
        elif entity_type == "entity":
            rows = session.query(EntityEntity.entity_id).filter(
                EntityEntity.user_id == user_id,
                EntityEntity.entity_id.in_(ids),
            ).all()
            found = {row[0] for row in rows}
        elif entity_type == "calendar_event":
            rows = session.query(CalendarEventEntity.event_id).filter(
                CalendarEventEntity.user_id == user_id,
                CalendarEventEntity.event_id.in_(ids),
                CalendarEventEntity.deleted_at.is_(None),
            ).all()
            found = {row[0] for row in rows}
        elif entity_type == "reminder":
            rows = session.query(ReminderEntity.reminder_id).filter(
                ReminderEntity.user_id == user_id,
                ReminderEntity.reminder_id.in_(ids),
            ).all()
            found = {row[0] for row in rows}
        elif entity_type == "routine":
            rows = session.query(RoutineEntity.routine_id).filter(
                RoutineEntity.user_id == user_id,
                RoutineEntity.routine_id.in_(ids),
            ).all()
            found = {row[0] for row in rows}
        elif entity_type == "link":
            rows = session.query(LinkActivityEntity.activity_id).filter(
                LinkActivityEntity.user_id == user_id,
                LinkActivityEntity.activity_id.in_(ids),
            ).all()
            found = {row[0] for row in rows}
        elif entity_type == "email":
            thread_key = func.coalesce(EmailEntity.thread_id, EmailEntity.email_id)
            rows = session.query(thread_key).filter(
                EmailEntity.user_id == user_id,
                thread_key.in_(ids),
            ).all()
            found = {row[0] for row in rows}
        elif entity_type == "rss_feed":
            rows = session.query(RssFeedEntity.rss_feed_id).filter(
                RssFeedEntity.user_id == user_id,
                RssFeedEntity.rss_feed_id.in_(ids),
                RssFeedEntity.deleted_at.is_(None),
            ).all()
            found = {row[0] for row in rows}
        else:
            continue
        mark(entity_type, ids, found)
    return resolved


def resolve_references(
    user_id: int,
    references: Iterable[Union[Tuple[str, str], Dict[str, Any]]],
    *,
    include_files: bool = True,
    include_modules: bool = True,
) -> Dict[str, bool]:
    """Batch owner-scoped existence for `(entity_type, id)` references.

    Host types resolve in one owner-scoped query per type; note file
    candidates (a DB miss that is a note path) share one `batch_note_meta`
    node stat; module carriers share one `POST /tag-carriers/<type>/resolve`
    call per type (ids chunked at 200). `include_files` / `include_modules`
    disable the external I/O for synchronous DB-only callers.
    """
    normalized: List[Tuple[str, str, str]] = []
    seen: set = set()
    for ref in references or ():
        if isinstance(ref, dict):
            raw_type = ref.get("entity_type")
            raw_id = ref.get("id")
        else:
            try:
                raw_type, raw_id = ref
            except Exception:
                continue
        entity_type = raw_type.strip() if isinstance(raw_type, str) else ""
        ident = raw_id.strip() if isinstance(raw_id, str) else ""
        key = f"{entity_type}:{ident}"
        if key in seen:
            continue
        seen.add(key)
        normalized.append((entity_type, ident, key))
    result: Dict[str, bool] = {key: False for _, _, key in normalized}
    host_groups: Dict[str, List[str]] = {}
    module_entries: List[Tuple[str, str]] = []
    for entity_type, ident, _ in normalized:
        if not entity_type or not ident:
            continue
        if entity_type in HOST_REFERENCE_TYPES:
            host_groups.setdefault(entity_type, []).append(ident)
        else:
            module_entries.append((entity_type, ident))
    if host_groups:
        with get_db() as session:
            result.update(_resolve_host_groups(session, user_id, host_groups))
    if include_files:
        note_candidates = [
            ident
            for entity_type, ident, key in normalized
            if entity_type == "note"
            and ident
            and not result.get(key, False)
            and _is_note_file_candidate(user_id, ident)
        ]
        if note_candidates:
            file_found = _batch_note_file_exists(user_id, note_candidates)
            for entity_type, ident, key in normalized:
                if entity_type == "note" and ident in file_found:
                    result[key] = True
    if include_modules and module_entries:
        carriers = _carrier_map(user_id)
        module_groups: Dict[str, List[str]] = {}
        for entity_type, ident in module_entries:
            if len(ident) <= MODULE_ID_MAX and entity_type in carriers:
                module_groups.setdefault(entity_type, []).append(ident)
        for entity_type, ids in module_groups.items():
            found = _module_carrier_resolve_batch(user_id, entity_type, carriers[entity_type], ids)
            for ident in ids:
                if ident in found:
                    result[f"{entity_type}:{ident}"] = True
    return result


def exists(user_id: int, entity_type: str, entity_id: str) -> bool:
    if not isinstance(entity_type, str) or not isinstance(entity_id, str):
        return False
    key = f"{entity_type.strip()}:{entity_id.strip()}"
    return resolve_references(user_id, [(entity_type, entity_id)]).get(key, False)
