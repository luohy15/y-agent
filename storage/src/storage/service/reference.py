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

from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import or_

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
from storage.service.module_carrier import declared_carriers
from storage.repository import chat as chat_repo
from storage.repository import email as email_repo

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
    carriers = _carrier_map(user_id)
    result: List[Dict[str, Any]] = [
        {"entity_type": entity_type, "source": "host", "module": None}
        for entity_type in HOST_REFERENCE_TYPES
    ]
    for entity_type in sorted(carriers):
        result.append({
            "entity_type": entity_type,
            "source": "module",
            "module": carriers[entity_type],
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


def _module_carrier_exists(user_id: int, entity_type: str, entity_id: str) -> bool:
    slug = _carrier_map(user_id).get(entity_type)
    if not slug:
        return False
    from agent.module_host import published_module_json

    try:
        payload = published_module_json(
            user_id,
            slug,
            "POST",
            f"/tag-carriers/{entity_type}/resolve",
            body={"ids": [entity_id]},
        )
    except Exception:
        return False
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return False
    for item in items:
        if not isinstance(item, dict) or item.get("id") != entity_id:
            continue
        title = item.get("title")
        if isinstance(title, str) and title.strip():
            return True
    return False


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


def exists(user_id: int, entity_type: str, entity_id: str) -> bool:
    if not isinstance(entity_type, str) or not isinstance(entity_id, str):
        return False
    ident = entity_id.strip()
    if not ident:
        return False
    if entity_type not in HOST_REFERENCE_TYPES:
        if len(ident) > MODULE_ID_MAX:
            return False
        return _module_carrier_exists(user_id, entity_type, ident)
    with get_db() as session:
        if entity_type == "todo":
            return session.query(TodoEntity.id).filter(
                TodoEntity.user_id == user_id,
                or_(TodoEntity.todo_id == ident, TodoEntity.global_id == ident),
            ).first() is not None
        if entity_type == "chat":
            return chat_repo.chat_exists(user_id, ident)
        if entity_type == "note":
            return session.query(NoteEntity.id).filter(
                NoteEntity.user_id == user_id,
                NoteEntity.deleted_at.is_(None),
                or_(NoteEntity.note_id == ident, NoteEntity.content_key == ident),
            ).first() is not None
        if entity_type == "entity":
            return session.query(EntityEntity.id).filter(
                EntityEntity.user_id == user_id,
                EntityEntity.entity_id == ident,
            ).first() is not None
        if entity_type == "calendar_event":
            return session.query(CalendarEventEntity.id).filter(
                CalendarEventEntity.user_id == user_id,
                CalendarEventEntity.event_id == ident,
                CalendarEventEntity.deleted_at.is_(None),
            ).first() is not None
        if entity_type == "reminder":
            return session.query(ReminderEntity.id).filter(
                ReminderEntity.user_id == user_id,
                ReminderEntity.reminder_id == ident,
            ).first() is not None
        if entity_type == "routine":
            return session.query(RoutineEntity.id).filter(
                RoutineEntity.user_id == user_id,
                RoutineEntity.routine_id == ident,
            ).first() is not None
        if entity_type == "link":
            return session.query(LinkActivityEntity.id).filter(
                LinkActivityEntity.user_id == user_id,
                LinkActivityEntity.activity_id == ident,
            ).first() is not None
        if entity_type == "email":
            return email_repo.thread_exists(user_id, ident)
        if entity_type == "rss_feed":
            return session.query(RssFeedEntity.id).filter(
                RssFeedEntity.user_id == user_id,
                RssFeedEntity.rss_feed_id == ident,
                RssFeedEntity.deleted_at.is_(None),
            ).first() is not None
    return False
