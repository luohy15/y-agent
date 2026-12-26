"""Tag service — cross-entity tag projection and lookup.

sync_tags() is the shared projection helper carrier slices (note/entity/todo
authoring surfaces and direct entity_tag carriers) call to keep entity_tag in
sync with their own tag source of truth. Email is the exception: its service
validates canonical thread keys and existing vocabulary before it writes.

Phase-2 carrier modules register their batch hydration resolvers via
register_resolver() from their own service module (do not edit the built-in
_RESOLVERS dict from parallel batches). get_by_tag() lazy-imports
storage.service.<entity_type> by convention so self-registration runs even
when only the tag CLI/API was loaded. Lookup hydrates one batch per
entity_type (todo 3226) so SQL work stays O(types), not O(rows).

Todo 3219 adds plan_rename() / apply_rename(): a single-session coordinated
rename/merge over authoring fields + entity_tag. Carriers are found through
entity_tag (exact source value); the CLI owns on-disk front matter.

Todo 3290 adds create_vocabulary(): a durable, owner-scoped canonical
tag_vocabulary row that can exist with zero entity_tag uses. list_vocabulary()
now left-joins tag_vocabulary with entity_tag so a newly created tag appears
with count 0, and apply_rename() keeps tag_vocabulary identity coordinated
with a rename/merge (registers the target, retires the source spelling).
"""

import hashlib
import importlib
import json
import re
from collections import defaultdict
from contextlib import contextmanager
from typing import Callable, Dict, List, Optional, Tuple

from sqlalchemy import func, or_, text
from sqlalchemy.orm.attributes import flag_modified

from storage.database.base import get_db
from storage.entity.chat import ChatEntity
from storage.entity.entity import EntityEntity
from storage.entity.entity_tag import EntityTagEntity
from storage.entity.note import NoteEntity
from storage.entity.tag_vocabulary import TagVocabularyEntity
from storage.entity.todo import TodoEntity
from storage.repository import entity as entity_repo
from storage.repository import entity_tag as tag_repo
from storage.repository import note as note_repo
from storage.repository import tag_vocabulary as vocabulary_repo
from storage.repository import todo as todo_repo
from storage.repository.chat import MANAGER_IDENTITY_GENERAL, effective_role_expr
from storage.role import ROOT_ROLE, effective_role
# Re-export write-time normalizers so carriers can keep authoring surfaces
# (todo.tags / front_matter.tags) in the same canonical form as entity_tag.
from storage.repository.entity_tag import normalize_tag, normalize_tags  # noqa: F401
from storage.service import entity as entity_service
from storage.service import note as note_service
from storage.service import todo as todo_service
from storage.util import get_unix_timestamp, get_utc_iso8601_timestamp

# (user_id, entity_ids) -> {entity_id: {"id": public_id, "title": display, ...}}
# Missing ids are omitted; get_by_tag falls back to {"id": entity_id}.
Resolver = Callable[[int, List[str]], Dict[str, Dict]]

AUTHORING_TYPES = frozenset({"todo", "note", "entity"})
DIRECT_TYPES = frozenset({
    "chat",
    "calendar_event",
    "reminder",
    "routine",
    "link",
    "email",
    "rss_feed",
})


class TagRenameError(ValueError):
    """Caller input failed for a tag rename/merge."""


class TagRenameConflict(RuntimeError):
    """Live state drifted from the planned rename/merge (map to HTTP 409)."""


def sync_tags(user_id: int, entity_type: str, entity_id: str, tags: List[str]) -> None:
    """Reconcile the entity_tag projection for one (entity_type, entity_id) to `tags`."""
    tag_repo.sync_tags(user_id, entity_type, entity_id, tags)


def vocabulary_has_tag(user_id: int, tag: str) -> bool:
    """Whether the exact canonical spelling is registered for this owner."""
    from storage.crypto.query import match_bidx

    with get_db() as session:
        return session.query(TagVocabularyEntity.id).filter(
            TagVocabularyEntity.user_id == user_id,
            match_bidx(session, user_id, TagVocabularyEntity.tag,
                       TagVocabularyEntity.tag_bidx, "tag", tag),
        ).first() is not None


def vocabulary_parent_tag(user_id: int, tag: str) -> Optional[str]:
    """The single parent tag spelling of an exact vocabulary row, or None.

    Unknown tags and root tags both return None.
    """
    with get_db() as session:
        row = vocabulary_repo.find_row(session, user_id, tag)
        if row is None or row.parent_id is None:
            return None
        parent = session.query(TagVocabularyEntity).filter_by(
            user_id=user_id, id=row.parent_id,
        ).first()
        return parent.tag if parent is not None else None


# Module tag carriers (todo 3838). Writes and carrier deletion serialize on
# the owner tag lock (advisory namespace 3397, shared with rename/merge and
# vocabulary retirement), taken with a bounded wait before any carrier read.
TAG_LOCK_TIMEOUT_MS = 5000
MODULE_ID_MAX = 128
MODULE_BATCH_MAX = 200


def _lock_owner_bounded(session, user_id: int) -> None:
    if session.bind.dialect.name == "postgresql":
        session.execute(text(f"SET LOCAL lock_timeout = '{int(TAG_LOCK_TIMEOUT_MS)}ms'"))
    vocabulary_repo.lock_owner(session, user_id)


def _module_carrier_slug(user_id: int, entity_type: str) -> Optional[str]:
    """Slug of the active version declaring entity_type (read-only claim lookup)."""
    from storage.service.module_carrier import HOST_TAG_CARRIERS, find_carrier_slug

    if entity_type in HOST_TAG_CARRIERS:
        return None
    return find_carrier_slug(user_id, entity_type)


def _require_declared_module_type(user_id: int, entity_type: str) -> None:
    if not isinstance(entity_type, str) or _module_carrier_slug(user_id, entity_type) is None:
        raise ValueError("entity_type is not a declared module tag carrier")


def _require_module_id(entity_id) -> str:
    if not isinstance(entity_id, str) or not entity_id or len(entity_id) > MODULE_ID_MAX:
        raise ValueError(f"module carrier ids are 1..{MODULE_ID_MAX} characters")
    return entity_id


def _require_module_target(user_id: int, entity_type: str, entity_id: str) -> None:
    """Prove a declared module carrier exists before a projection write.

    Called while the owner tag lock is held. The carrier module answers from
    its own committed rows over a separate session, so a carrier deleted by a
    transaction that held the lock first is already absent here. A disabled
    claim, a resolve miss or an outage refuses the write.
    """
    slug = _module_carrier_slug(user_id, entity_type)
    from storage.service.module_carrier import find_carrier_slug

    if slug is None or find_carrier_slug(user_id, entity_type, enabled_only=True) != slug:
        raise LookupError("carrier module is not available")
    from agent.module_host import published_module_json

    try:
        payload = published_module_json(
            user_id,
            slug,
            "POST",
            f"/tag-carriers/{entity_type}/resolve",
            body={"ids": [entity_id]},
        )
    except Exception as exc:
        raise LookupError("carrier target was not found") from exc
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list) or not any(
        isinstance(item, dict) and item.get("id") == entity_id
        and isinstance(item.get("title"), str) and item["title"].strip()
        for item in items
    ):
        raise LookupError("carrier target was not found")


def add_tags(user_id: int, entity_type: str, entity_id: str, tags: List[str]) -> List[str]:
    """Validate a complete batch before any membership write, in one transaction."""
    from storage.service.module_carrier import is_known_module_carrier

    if entity_type == "email":
        from storage.service import email as email_service
        email_service._require_thread(user_id, entity_id)
        tags = [email_service._canonical_vocabulary_tag(tag) for tag in tags]
    module_carrier = (is_known_module_carrier(entity_type)
                      or _module_carrier_slug(user_id, entity_type) is not None)
    if module_carrier:
        _require_module_id(entity_id)
    with get_db() as session:
        _lock_owner_bounded(session, user_id)
        normalized = tag_repo.require_known_tags(session, user_id, tags)
        if module_carrier:
            _require_module_target(user_id, entity_type, entity_id)
        return [tag for tag in normalized if tag_repo.add_tag_locked(
            session, user_id, entity_type, entity_id, tag,
        )]


def add_tag(
    user_id: int,
    entity_type: str,
    entity_id: str,
    tag: str,
    *,
    require_existing: bool = True,
) -> bool:
    """Add an existing tag; the compatibility flag cannot enable creation."""
    return bool(add_tags(user_id, entity_type, entity_id, [tag]))


def remove_tag(user_id: int, entity_type: str, entity_id: str, tag: str) -> bool:
    if entity_type == "email":
        from storage.service import email as email_service
        return email_service.remove_tag(user_id, entity_id, tag)
    from storage.service.module_carrier import is_known_module_carrier

    if not is_known_module_carrier(entity_type) and _module_carrier_slug(user_id, entity_type) is None:
        return tag_repo.remove_tag(user_id, entity_type, entity_id, tag)
    if not normalize_tag(tag):
        return False
    _require_module_id(entity_id)
    with get_db() as session:
        _lock_owner_bounded(session, user_id)
        _require_module_target(user_id, entity_type, entity_id)
        return tag_repo.remove_tag_locked(session, user_id, entity_type, entity_id, tag)


class ModuleTagTransaction:
    """Handle yielded by `module_tag_transaction`; the session holds the owner lock."""

    def __init__(self, session, user_id: int, entity_type: str):
        self.session = session
        self._user_id = user_id
        self._entity_type = entity_type

    def delete_memberships(self, entity_id: str) -> int:
        _require_module_id(entity_id)
        return tag_repo.delete_for_entity_locked(
            self.session, self._user_id, self._entity_type, entity_id
        )


@contextmanager
def module_tag_transaction(user_id: int, entity_type: str):
    """Owner-locked host transaction for one declared module carrier type."""
    from storage.service.module_carrier import HOST_TAG_CARRIERS, is_known_module_carrier, find_carrier_slug
    from agent.module_host import ModuleTagUnavailableError

    if not isinstance(entity_type, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", entity_type) or entity_type in HOST_TAG_CARRIERS:
        raise ValueError("entity_type is not a declared module tag carrier")
    known = is_known_module_carrier(entity_type)
    slug = _module_carrier_slug(user_id, entity_type)
    if not known and slug is None:
        raise ValueError("entity_type is not a declared module tag carrier")
    if slug is None or find_carrier_slug(user_id, entity_type, enabled_only=True) != slug:
        raise ModuleTagUnavailableError("carrier module is not available")
    with get_db() as session:
        _lock_owner_bounded(session, user_id)
        yield ModuleTagTransaction(session, user_id, entity_type)


def list_tags(user_id: int, entity_type: str, entity_id: str) -> List[str]:
    return tag_repo.list_tags(user_id, entity_type, entity_id)


def delete_for_entity(user_id: int, entity_type: str, entity_id: str) -> int:
    return tag_repo.delete_for_entity(user_id, entity_type, entity_id)


def delete_module_memberships(user_id: int, entity_type: str, entity_id: str) -> int:
    _require_declared_module_type(user_id, entity_type)
    _require_module_id(entity_id)
    with get_db() as session:
        _lock_owner_bounded(session, user_id)
        return tag_repo.delete_for_entity_locked(session, user_id, entity_type, entity_id)


def memberships_for(user_id: int, entity_type: str, entity_ids: List[str]) -> Dict[str, List[str]]:
    _require_declared_module_type(user_id, entity_type)
    if not isinstance(entity_ids, list) or len(entity_ids) > MODULE_BATCH_MAX:
        raise ValueError(f"at most {MODULE_BATCH_MAX} module carrier ids per call")
    for entity_id in entity_ids:
        _require_module_id(entity_id)
    return tag_repo.memberships_for(user_id, entity_type, entity_ids)


def ids_for_exact_tag(
    user_id: int,
    entity_type: str,
    tag: str,
    *,
    cursor: Optional[str] = None,
    limit: int = MODULE_BATCH_MAX,
) -> Dict:
    _require_declared_module_type(user_id, entity_type)
    if type(limit) is not int or not 1 <= limit <= MODULE_BATCH_MAX:
        raise ValueError(f"limit must be 1..{MODULE_BATCH_MAX}")
    if cursor is not None:
        _require_module_id(cursor)
    ids = tag_repo.ids_for_exact_tag(user_id, entity_type, tag, cursor=cursor, limit=limit + 1)
    more = len(ids) > limit
    ids = ids[:limit]
    return {"ids": ids, "next_cursor": ids[-1] if more and ids else None}


def _resolve_todos(user_id: int, entity_ids: List[str]) -> Dict[str, Dict]:
    if not entity_ids:
        return {}
    # updated_at_unix is the todo row's own timestamp (not effective chat activity).
    # Present so presentation clients (tag module) can sort without a second fetch.
    # created_at (todo 3384) is the row's own nullable ISO creation timestamp, so
    # presentation clients can render it without deriving it from the todo ID.
    return todo_repo.find_tag_rows_by_ids(user_id, entity_ids)


def _resolve_notes(user_id: int, entity_ids: List[str]) -> Dict[str, Dict]:
    if not entity_ids:
        return {}
    # created_at (todo 3387) is the row's own nullable ISO creation timestamp,
    # so presentation clients can sort notes by creation time without a
    # separate fetch, matching the todo row's created_at (todo 3384).
    return note_repo.find_tag_rows_by_ids(user_id, entity_ids)


def _resolve_entities(user_id: int, entity_ids: List[str]) -> Dict[str, Dict]:
    if not entity_ids:
        return {}
    return entity_repo.find_tag_rows_by_ids(user_id, entity_ids)


# Built-in resolvers for the three existing authoring-surface carriers (S0).
# Phase-2 carriers register via register_resolver() from their own modules.
_RESOLVERS: Dict[str, Resolver] = {
    "todo": _resolve_todos,
    "note": _resolve_notes,
    "entity": _resolve_entities,
}


def _strip_carrier_items(entity_ids: List[str], payload) -> Dict[str, Dict]:
    """Keep only requested ids and the title field. Anything else is dropped."""
    wanted = set(entity_ids)
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return {}
    found: Dict[str, Dict] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        entity_id = item.get("id")
        title = item.get("title")
        if entity_id not in wanted or entity_id in found or not isinstance(title, str):
            continue
        title = title.strip()
        if not title:
            continue
        found[entity_id] = {"id": entity_id, "title": title[:200]}
    return found


def _hydrate_module_carrier(
    user_id: int, entity_type: str, entity_ids: List[str], slug: Optional[str]
) -> Dict[str, Dict]:
    """One published-module call per declared type. Failure yields no rows (bare ids).

    `slug` comes from the request's enabled claim map; an undeclared type is
    never called.
    """
    if not slug:
        return {}
    try:
        from agent.module_host import published_module_json
        payload = published_module_json(
            user_id,
            slug,
            "POST",
            f"/tag-carriers/{entity_type}/resolve",
            body={"ids": list(entity_ids)},
        )
    except Exception:
        return {}
    return _strip_carrier_items(entity_ids, payload)


def register_resolver(entity_type: str, resolver: Resolver) -> None:
    """Register a batch hydration resolver for an entity_type (idempotent overwrite).

    Call from the carrier's own service module at import time so parallel
    phase-2 batches never need to edit this file's resolver dict. The resolver
    receives (user_id, entity_ids) and returns {entity_id: hydrated_row}.
    """
    _RESOLVERS[entity_type] = resolver


def _get_resolver(entity_type: str) -> Optional[Resolver]:
    """Return a registered resolver, lazy-importing storage.service.<type> first."""
    resolver = _RESOLVERS.get(entity_type)
    if resolver is not None:
        return resolver
    try:
        importlib.import_module(f"storage.service.{entity_type}")
    except ImportError:
        return None
    return _RESOLVERS.get(entity_type)


def get_by_tag(user_id: int, tag: str, prefix: bool = False) -> Dict[str, List[Dict]]:
    """Find everything tagged `tag`, grouped by entity_type and hydrated through
    each type's own service (public id + display title). entity_types without a
    registered resolver fall back to {"id": entity_id}. Output order within each
    type matches the projection query order.
    """
    from storage.service.module_carrier import carrier_map

    pairs, claim_rows = tag_repo.find_by_tag_with_carriers(user_id, tag, prefix=prefix)
    # Exact lookups expand the tag family (todo 5048), so one carrier can carry
    # both a parent and a child tag; keep each carrier once in projection order.
    seen_pairs = set()
    unique_pairs = []
    for pair in pairs:
        if pair not in seen_pairs:
            seen_pairs.add(pair)
            unique_pairs.append(pair)
    pairs = unique_pairs
    carriers = carrier_map(claim_rows)
    ids_by_type: Dict[str, List[str]] = defaultdict(list)
    for entity_type, entity_id in pairs:
        ids_by_type[entity_type].append(entity_id)

    hydrated_by_type: Dict[str, Dict[str, Dict]] = {}
    for entity_type, entity_ids in ids_by_type.items():
        resolver = _get_resolver(entity_type)
        if resolver is None:
            hydrated_by_type[entity_type] = _hydrate_module_carrier(
                user_id, entity_type, entity_ids, carriers.get(entity_type)
            )
            continue
        hydrated_by_type[entity_type] = resolver(user_id, entity_ids) or {}

    grouped: Dict[str, List[Dict]] = defaultdict(list)
    for entity_type, entity_id in pairs:
        item = hydrated_by_type.get(entity_type, {}).get(entity_id)
        grouped[entity_type].append(item if item is not None else {"id": entity_id})
    return dict(grouped)


def list_vocabulary(user_id: int) -> List[Dict[str, object]]:
    """Durable vocabulary rows with direct usage counts (0 for an unused tag).

    Each row is {"tag", "count", "parent"} where count is the tag's own direct
    entity_tag uses (no family roll-up; todo 5048 decision 4) and parent is the
    single parent tag spelling or None. Reads tag_vocabulary rather than
    entity_tag.distinct_tags() so a tag created via create_vocabulary() with no
    carrier yet still appears, with count 0.
    """
    with get_db() as session:
        from storage.crypto.query import active
        vocabulary = session.query(TagVocabularyEntity).filter_by(user_id=user_id).all()
        if active(session, user_id):
            usage: dict[str, int] = {}
            for row in session.query(EntityTagEntity).filter_by(user_id=user_id).all():
                usage[row.tag] = usage.get(row.tag, 0) + 1
        else:
            usage = {
                row[0]: row[1]
                for row in session.query(EntityTagEntity.tag, func.count(EntityTagEntity.id))
                .filter_by(user_id=user_id)
                .group_by(EntityTagEntity.tag)
                .all()
            }
        tags_by_id = {row.id: row.tag for row in vocabulary}
        rows = [
            {
                "tag": row.tag,
                "count": usage.get(row.tag, 0),
                "parent": tags_by_id.get(row.parent_id),
            }
            for row in vocabulary
        ]
        return sorted(rows, key=lambda row: row["tag"])


class TagVocabularyError(ValueError):
    """Caller input failed canonical vocabulary syntax validation."""


_TAG_SEGMENT_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def _validate_tag_syntax(tag: str) -> None:
    """Validate new flat names; registered legacy spellings remain usable."""
    if len(tag) > 40 or not _TAG_SEGMENT_RE.fullmatch(tag):
        raise TagVocabularyError(
            f"invalid tag syntax: {tag!r}; use lowercase alphanumeric words "
            "joined by single hyphens, at most 40 characters (no slashes)"
        )


def create_vocabulary(user_id: int, tag: str, *, allow_unusual: bool = False) -> Dict[str, object]:
    """Explicit registration; unusual new names require acknowledgement."""
    from storage.entity.tag_vocabulary import TagVocabularyEntity

    canonical = normalize_tag(tag)
    if not canonical:
        raise TagVocabularyError("tag must not be blank")
    with get_db() as session:
        vocabulary_repo.lock_owner(session, user_id)
        if session.query(TagVocabularyEntity.id).filter_by(user_id=user_id, tag=canonical).first():
            return {"tag": canonical, "created": False}
        _validate_tag_syntax(canonical)
        if len(canonical) >= 20 and "-" not in canonical and not allow_unusual:
            raise TagVocabularyError(
                "unusual tag requires acknowledgement: retry with allow_unusual=true "
                "(CLI: --allow-unusual) only if this spelling is intentional"
            )
        created = vocabulary_repo.ensure(session, user_id, canonical)
        return {"tag": canonical, "created": created}


def delete_vocabulary(user_id: int, tag: str) -> Dict[str, object]:
    """Retire an exact spelling only when no memberships, children or Manager bindings remain.

    Raises TagVocabularyError for blank input, LookupError for an absent tag,
    and vocabulary_repo.TagVocabularyConflict for nonempty vocabulary, a tag
    that still has child tags, or a tag still bound to chat Manager sessions
    (including historical rows).
    """
    if not isinstance(tag, str) or not tag.strip():
        raise TagVocabularyError("tag must not be blank")
    vocabulary_repo.delete_empty(user_id, tag)
    return {"tag": tag, "deleted": True}


def set_vocabulary_parent(
    user_id: int, tag: str, parent: Optional[str] = None
) -> Dict[str, object]:
    """Set or clear (parent=None) one tag's single parent (todo 5048).

    Raises TagVocabularyError for blank input, LookupError when the tag or its
    proposed parent is not in this owner's vocabulary, and
    vocabulary_repo.TagVocabularyConflict for a self-parent or a cycle.
    """
    if not isinstance(tag, str) or not tag.strip():
        raise TagVocabularyError("tag must not be blank")
    if parent is not None:
        if not isinstance(parent, str) or not parent.strip():
            raise TagVocabularyError("parent must be a non-empty string or null")
    return vocabulary_repo.set_parent(user_id, tag, parent)


# Authoring-surface carriers that predate entity_tag and need a one-shot backfill.
_BACKFILL_TYPES = ("note", "entity", "todo")
_PAGE_SIZE = 200


def _tags_from_front_matter(front_matter: Optional[Dict]) -> List[str]:
    if not isinstance(front_matter, dict):
        return []
    return normalize_tags(front_matter.get("tags"))


def _iter_notes(user_id: int):
    offset = 0
    while True:
        batch = note_service.list_notes(user_id, limit=_PAGE_SIZE, offset=offset)
        if not batch:
            break
        for note in batch:
            yield note
        if len(batch) < _PAGE_SIZE:
            break
        offset += _PAGE_SIZE


def _iter_entities(user_id: int):
    offset = 0
    while True:
        batch = entity_service.list_entities(user_id, limit=_PAGE_SIZE, offset=offset)
        if not batch:
            break
        for entity in batch:
            yield entity
        if len(batch) < _PAGE_SIZE:
            break
        offset += _PAGE_SIZE


def _iter_todos(user_id: int):
    offset = 0
    while True:
        batch = todo_service.list_todos(user_id, limit=_PAGE_SIZE, offset=offset)
        if not batch:
            break
        for todo in batch:
            yield todo
        if len(batch) < _PAGE_SIZE:
            break
        offset += _PAGE_SIZE


def _backfill_carrier(user_id, entity_type, entity_id, tags, dry_run, stats):
    try:
        with get_db() as session:
            tag_repo.require_known_tags(session, user_id, tags)
            if not dry_run:
                tag_repo.sync_tags_locked(session, user_id, entity_type, entity_id, tags)
    except tag_repo.UnknownTagError as exc:
        stats["skipped"].append({"id": entity_id, "reason": str(exc)})
        return False
    return True


def backfill_tags(
    user_id: int,
    *,
    dry_run: bool = False,
    entity_types: Optional[List[str]] = None,
    limit: Optional[int] = None,
) -> Dict:
    """Project pre-existing authoring-surface tags into entity_tag.

    Source of truth (DB columns, not EC2 markdown files):
      - note:   note.front_matter.tags
      - entity: entity.front_matter.tags
      - todo:   todo.tags

    Uses sync_tags so re-runs are idempotent (reconcile, no duplicates).
    Skips items with no tags (does not wipe rows added via y tag add alone).
    Scoped to one user. Direct carriers have no authoring-column backfill.
    """
    wanted = set(entity_types) if entity_types else set(_BACKFILL_TYPES)
    unknown = wanted - set(_BACKFILL_TYPES)
    if unknown:
        raise ValueError(f"unsupported backfill types: {sorted(unknown)}; allowed: {list(_BACKFILL_TYPES)}")

    by_type: Dict[str, Dict] = {}
    total_synced = 0
    total_tag_rows = 0

    if "note" in wanted:
        stats = {"scanned": 0, "with_tags": 0, "synced": 0, "tag_rows": 0, "skipped": []}
        for note in _iter_notes(user_id):
            stats["scanned"] += 1
            tags = _tags_from_front_matter(note.front_matter)
            if not tags:
                continue
            stats["with_tags"] += 1
            if not _backfill_carrier(user_id, "note", note.note_id, tags, dry_run, stats):
                continue
            stats["synced"] += 1
            stats["tag_rows"] += len(tags)
            if limit is not None and stats["synced"] >= limit:
                break
        by_type["note"] = stats
        total_synced += stats["synced"]
        total_tag_rows += stats["tag_rows"]

    if "entity" in wanted:
        stats = {"scanned": 0, "with_tags": 0, "synced": 0, "tag_rows": 0, "skipped": []}
        for entity in _iter_entities(user_id):
            stats["scanned"] += 1
            tags = _tags_from_front_matter(entity.front_matter)
            if not tags:
                continue
            stats["with_tags"] += 1
            if not _backfill_carrier(user_id, "entity", entity.entity_id, tags, dry_run, stats):
                continue
            stats["synced"] += 1
            stats["tag_rows"] += len(tags)
            if limit is not None and stats["synced"] >= limit:
                break
        by_type["entity"] = stats
        total_synced += stats["synced"]
        total_tag_rows += stats["tag_rows"]

    if "todo" in wanted:
        stats = {"scanned": 0, "with_tags": 0, "synced": 0, "tag_rows": 0, "skipped": []}
        for todo in _iter_todos(user_id):
            stats["scanned"] += 1
            tags = normalize_tags(todo.tags)
            if not tags:
                continue
            stats["with_tags"] += 1
            if not _backfill_carrier(user_id, "todo", todo.todo_id, tags, dry_run, stats):
                continue
            stats["synced"] += 1
            stats["tag_rows"] += len(tags)
            if limit is not None and stats["synced"] >= limit:
                break
        by_type["todo"] = stats
        total_synced += stats["synced"]
        total_tag_rows += stats["tag_rows"]

    return {
        "user_id": user_id,
        "dry_run": dry_run,
        "by_type": by_type,
        "total_synced": total_synced,
        "total_tag_rows": total_tag_rows,
    }


def _tags_of(value) -> List:
    if isinstance(value, list):
        return list(value)
    if isinstance(value, str):
        return [value]
    return []


def _apply_mapping(tags: List, mapping: Dict[str, List[str]]):
    out, seen = [], set()
    replaced, dropped = [], []
    for tag in tags:
        if not isinstance(tag, str):
            out.append(tag)
            continue
        targets = mapping.get(tag)
        if targets is None:
            targets = [tag]
        else:
            replaced.append({"from": tag, "to": list(targets)})
        for new in targets:
            if new in seen:
                dropped.append({"from": tag, "to": new})
                continue
            seen.add(new)
            out.append(new)
    return out, replaced, dropped


def _validate_rename_args(source: str, target: str) -> List[str]:
    if not isinstance(source, str) or not source:
        raise TagRenameError("source must be a non-empty string")
    if not isinstance(target, str) or not target:
        raise TagRenameError("target must be a non-empty string")
    if source == target:
        raise TagRenameError("source and target must differ")
    canonical = normalize_tag(target)
    if canonical != target:
        raise TagRenameError(
            f"target must already be canonical (got {target!r}, expected {canonical!r})"
        )
    return [target]


def _carrier_title(entity_type: str, row) -> str:
    if entity_type == "todo":
        return row.name
    if entity_type == "note":
        return row.content_key
    if entity_type == "entity":
        return row.name
    return ""


def _load_authoring_row(session, user_id: int, entity_type: str, entity_id: str):
    if entity_type == "todo":
        return session.query(TodoEntity).filter_by(user_id=user_id, todo_id=entity_id).one_or_none()
    if entity_type == "note":
        return session.query(NoteEntity).filter(
            NoteEntity.user_id == user_id,
            NoteEntity.note_id == entity_id,
            NoteEntity.deleted_at.is_(None),
        ).one_or_none()
    if entity_type == "entity":
        return session.query(EntityEntity).filter_by(
            user_id=user_id, entity_id=entity_id
        ).one_or_none()
    return None


def _authoring_tags(entity_type: str, row) -> List:
    if entity_type == "todo":
        return _tags_of(row.tags)
    fm = row.front_matter if isinstance(row.front_matter, dict) else None
    return _tags_of(fm.get("tags") if fm else None)


def _public_projection_item(item: Dict) -> Dict:
    """Strip internal row ids before a plan crosses the host boundary."""
    out = {
        "entity_type": item["entity_type"],
        "entity_id": item["entity_id"],
        "from": item["from"],
        "to": item["to"],
    }
    return out


def compute_plan_hash(plan: Dict) -> str:
    """Stable hash over the semantic DB plan (files/blockers are CLI-local)."""
    payload = {
        "mode": plan["mode"],
        "source": plan["source"],
        "target": plan["target"],
        "manager_chats": sorted(
            plan.get("manager_chats", []), key=lambda c: c["chat_id"],
        ),
        "manager_chat_conflict": plan.get("manager_chat_conflict", False),
        "hierarchy": plan.get("hierarchy"),
        "carriers": sorted(
            [
                {
                    "entity_type": c["entity_type"],
                    "entity_id": c["entity_id"],
                    "tags_before": c["tags_before"],
                    "tags_after": c["tags_after"],
                    "content_key": c.get("content_key"),
                }
                for c in plan["carriers"]
            ],
            key=lambda c: (c["entity_type"], c["entity_id"]),
        ),
        "projection": {
            "updates": sorted(
                plan["projection"]["updates"],
                key=lambda i: (i["entity_type"], i["entity_id"], i["from"], i["to"]),
            ),
            "deletes": sorted(
                plan["projection"]["deletes"],
                key=lambda i: (i["entity_type"], i["entity_id"], i["from"], i["to"]),
            ),
            "inserts": sorted(
                plan["projection"]["inserts"],
                key=lambda i: (i["entity_type"], i["entity_id"], i["to"]),
            ),
        },
        "source_exists": plan["source_exists"],
        "target_exists": plan["target_exists"],
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _active_chat_identity_clause(identity: str):
    if identity == MANAGER_IDENTITY_GENERAL:
        return or_(ChatEntity.manager_identity.is_(None), ChatEntity.manager_identity == identity)
    return ChatEntity.manager_identity == identity


def _hierarchy_plan(rows, source: str, target: str):
    """Plan vocabulary parent links for a rename/merge; returns (info, blocker).

    Children of `source` move under `target`; a new or parentless `target`
    adopts `source`'s parent. A conflicting existing target parent and any
    resulting cycle are blockers resolved by the caller.
    """
    by_id = {row.id: row for row in rows}
    source_row = next((row for row in rows if row.tag == source), None)
    target_row = next((row for row in rows if row.tag == target), None)

    def parent_tag(row):
        if row is None or row.parent_id is None:
            return None
        parent = by_id.get(row.parent_id)
        return parent.tag if parent is not None else None

    hierarchy = {
        "source_parent": parent_tag(source_row),
        "target_parent": parent_tag(target_row),
        "children": sorted(
            row.tag for row in rows
            if source_row is not None and row.parent_id == source_row.id
        ),
    }
    if source_row is None:
        return hierarchy, None
    source_parent_id = source_row.parent_id
    if (
        target_row is not None
        and source_parent_id is not None
        and source_parent_id != target_row.id
        and target_row.parent_id is not None
        and target_row.parent_id != source_parent_id
        and target_row.parent_id != source_row.id
    ):
        return hierarchy, {
            "kind": "hierarchy_parent_conflict",
            "source": source,
            "target": target,
            "source_parent": hierarchy["source_parent"],
            "target_parent": hierarchy["target_parent"],
        }
    target_node = target_row.id if target_row is not None else "__new_target__"
    parent_map = {row.id: row.parent_id for row in rows}
    parent_map.pop(source_row.id)
    if target_row is None:
        parent_map[target_node] = source_parent_id
    elif target_row.parent_id == source_row.id:
        parent_map[target_row.id] = source_parent_id
    elif target_row.parent_id is None and source_parent_id != target_row.id:
        parent_map[target_row.id] = source_parent_id
    for row in rows:
        if row.parent_id == source_row.id and (target_row is None or row.id != target_row.id):
            parent_map[row.id] = target_node
    for node in parent_map:
        seen = set()
        cursor = node
        while cursor is not None:
            if cursor in seen:
                return hierarchy, {
                    "kind": "hierarchy_cycle",
                    "source": source,
                    "target": target,
                }
            seen.add(cursor)
            cursor = parent_map.get(cursor)
    return hierarchy, None


def _verify_hierarchy(session, user_id: int) -> None:
    """Fail closed if a rename/merge left a dangling parent or a cycle."""
    rows = vocabulary_repo.all_rows(session, user_id)
    by_id = {row.id: row for row in rows}
    for row in rows:
        if row.parent_id is not None and row.parent_id not in by_id:
            raise TagRenameConflict(
                f"tag {row.tag!r} has a dangling parent reference after rename"
            )
    for row in rows:
        seen = {row.id}
        cursor = row.parent_id
        while cursor is not None:
            if cursor in seen:
                raise TagRenameConflict(
                    f"tag hierarchy cycle remains after rename at {row.tag!r}"
                )
            seen.add(cursor)
            parent = by_id.get(cursor)
            cursor = parent.parent_id if parent is not None else None


def _build_rename_plan(session, user_id: int, source: str, target: str) -> Dict:
    targets = _validate_rename_args(source, target)
    vocabulary_rows = vocabulary_repo.all_rows(session, user_id)
    vocabulary_by_tag = {row.tag: row for row in vocabulary_rows}
    if target not in vocabulary_by_tag:
        try:
            _validate_tag_syntax(target)
        except TagVocabularyError as exc:
            raise TagRenameError(str(exc)) from exc
        if len(target) >= 20 and "-" not in target:
            raise TagRenameError("unusual rename target must first be explicitly created with acknowledgement")
    mapping = {source: targets}

    source_pairs = (
        session.query(EntityTagEntity.entity_type, EntityTagEntity.entity_id)
        .filter_by(user_id=user_id, tag=source)
        .all()
    )
    carrier_keys = sorted({(etype, eid) for etype, eid in source_pairs})

    vocabulary_tags = {
        row.tag for row in (vocabulary_by_tag.get(source), vocabulary_by_tag.get(target))
        if row is not None
    }
    hierarchy, hierarchy_blocker = _hierarchy_plan(vocabulary_rows, source, target)
    manager_chat_rows = (
        session.query(ChatEntity.chat_id, ChatEntity.role, ChatEntity.topic)
        .filter_by(user_id=user_id, manager_identity=source)
        .order_by(ChatEntity.chat_id)
        .all()
    )
    manager_chats = [
        {
            "chat_id": row.chat_id,
            "active": effective_role(row.role, row.topic) == ROOT_ROLE,
        }
        for row in manager_chat_rows
    ]
    target_has_active = (
        session.query(ChatEntity.id).filter(
            ChatEntity.user_id == user_id,
            effective_role_expr(ROOT_ROLE),
            _active_chat_identity_clause(target),
        ).first()
        is not None
    )
    manager_chat_conflict = target_has_active and any(
        chat["active"] for chat in manager_chats
    )
    source_exists = source in vocabulary_tags or bool(source_pairs) or bool(manager_chats)
    target_exists = target in vocabulary_tags or (
        session.query(EntityTagEntity.id)
        .filter_by(user_id=user_id, tag=target)
        .first()
        is not None
    )
    mode = "merge" if target_exists else "rename"

    # Prefetch projection tags only for the affected carriers.
    existing_by_carrier: Dict[Tuple[str, str], List[str]] = defaultdict(list)
    if carrier_keys:
        type_ids: Dict[str, List[str]] = defaultdict(list)
        for etype, eid in carrier_keys:
            type_ids[etype].append(eid)
        for etype, eids in type_ids.items():
            rows = (
                session.query(EntityTagEntity)
                .filter(
                    EntityTagEntity.user_id == user_id,
                    EntityTagEntity.entity_type == etype,
                    EntityTagEntity.entity_id.in_(eids),
                )
                .all()
            )
            for row in rows:
                existing_by_carrier[(row.entity_type, row.entity_id)].append(row.tag)
        for key in existing_by_carrier:
            existing_by_carrier[key] = sorted(existing_by_carrier[key])

    module_types = set()
    try:
        from storage.service.module_carrier import declared_carriers
        module_types = set(declared_carriers(session, user_id))
    except Exception:
        module_types = set()

    carriers = []
    blockers = []
    if hierarchy_blocker is not None:
        blockers.append(hierarchy_blocker)
    for entity_type, entity_id in carrier_keys:
        if entity_type in AUTHORING_TYPES:
            row = _load_authoring_row(session, user_id, entity_type, entity_id)
            if row is None:
                blockers.append({
                    "kind": "missing_authoring_carrier",
                    "entity_type": entity_type,
                    "entity_id": entity_id,
                })
                continue
            tags_before = _authoring_tags(entity_type, row)
            if source not in tags_before:
                blockers.append({
                    "kind": "authoring_missing_source",
                    "entity_type": entity_type,
                    "entity_id": entity_id,
                    "tags": tags_before,
                })
                continue
            tags_after, replaced, dropped = _apply_mapping(tags_before, mapping)
            entry = {
                "entity_type": entity_type,
                "entity_id": entity_id,
                "title": _carrier_title(entity_type, row),
                "tags_before": tags_before,
                "tags_after": tags_after,
                "replaced": replaced,
                "dropped": dropped,
            }
            if entity_type == "note":
                entry["content_key"] = row.content_key
            carriers.append(entry)
        elif entity_type in DIRECT_TYPES or entity_type in module_types:
            tags_before = list(existing_by_carrier[(entity_type, entity_id)])
            tags_after, replaced, dropped = _apply_mapping(tags_before, mapping)
            carriers.append({
                "entity_type": entity_type,
                "entity_id": entity_id,
                "title": "",
                "tags_before": tags_before,
                "tags_after": tags_after,
                "replaced": replaced,
                "dropped": dropped,
            })
        else:
            blockers.append({
                "kind": "unknown_entity_type",
                "entity_type": entity_type,
                "entity_id": entity_id,
            })

    # Projection: only rewrite rows that currently hold the exact source value.
    # Carrier already has target -> delete source row; otherwise update in place.
    # inserts stay in the structure so a later 1->N split can reuse it.
    # Private ops keep the row id for the apply transaction; the public envelope
    # returned to modules never includes internal integer PKs.
    tag_rows = (
        session.query(EntityTagEntity)
        .filter_by(user_id=user_id, tag=source)
        .order_by(EntityTagEntity.entity_type, EntityTagEntity.entity_id, EntityTagEntity.id)
        .all()
    )
    existing_sets: Dict[Tuple[str, str], set] = {
        key: set(values) for key, values in existing_by_carrier.items()
    }
    for row in tag_rows:
        existing_sets.setdefault((row.entity_type, row.entity_id), set()).add(row.tag)

    private_ops = {"updates": [], "deletes": [], "inserts": []}
    for row in tag_rows:
        key = (row.entity_type, row.entity_id)
        pending = [t for t in targets if t not in existing_sets[key]]
        if not pending:
            private_ops["deletes"].append({
                "id": row.id,
                "entity_type": row.entity_type,
                "entity_id": row.entity_id,
                "from": row.tag,
                "to": targets[0],
            })
        else:
            private_ops["updates"].append({
                "id": row.id,
                "entity_type": row.entity_type,
                "entity_id": row.entity_id,
                "from": row.tag,
                "to": pending[0],
            })
            for extra in pending[1:]:
                private_ops["inserts"].append({
                    "entity_type": row.entity_type,
                    "entity_id": row.entity_id,
                    "from": row.tag,
                    "to": extra,
                })
            existing_sets[key].update(pending)
        existing_sets[key].discard(row.tag)

    projection = {
        "updates": [_public_projection_item(i) for i in private_ops["updates"]],
        "deletes": [_public_projection_item(i) for i in private_ops["deletes"]],
        "inserts": [_public_projection_item(i) for i in private_ops["inserts"]],
    }

    files = [
        {
            "entity_type": "note",
            "entity_id": c["entity_id"],
            "content_key": c["content_key"],
            "tags_before": c["tags_before"],
            "tags_after": c["tags_after"],
        }
        for c in carriers
        if c["entity_type"] == "note" and c.get("content_key")
    ]

    plan = {
        "mode": mode,
        "source": source,
        "target": target,
        "source_exists": source_exists,
        "target_exists": target_exists,
        "manager_chats": manager_chats,
        "manager_chat_conflict": manager_chat_conflict,
        "hierarchy": hierarchy,
        "carriers": carriers,
        "files": files,
        "blockers": blockers,
        "projection": projection,
        "summary": {
            "carriers_total": len(carriers),
            "carriers_by_type": {
                t: sum(1 for c in carriers if c["entity_type"] == t)
                for t in sorted({c["entity_type"] for c in carriers})
            },
            "files": len(files),
            "blockers": len(blockers),
            "manager_chats": len(manager_chats),
            "projection_updates": len(projection["updates"]),
            "projection_deletes": len(projection["deletes"]),
            "projection_inserts": len(projection["inserts"]),
        },
    }
    plan["plan_hash"] = compute_plan_hash(plan)
    # Transaction-private only; stripped before any host/module return.
    plan["_projection_ops"] = private_ops
    return plan


def _public_plan(plan: Dict) -> Dict:
    """Return the API/journal envelope without private transaction fields."""
    return {
        "mode": plan["mode"],
        "source": plan["source"],
        "target": plan["target"],
        "source_exists": plan["source_exists"],
        "target_exists": plan["target_exists"],
        "manager_chats": plan["manager_chats"],
        "manager_chat_conflict": plan["manager_chat_conflict"],
        "hierarchy": plan.get("hierarchy", {}),
        "carriers": plan["carriers"],
        "files": plan["files"],
        "blockers": plan["blockers"],
        "projection": plan["projection"],
        "summary": plan["summary"],
        "plan_hash": plan["plan_hash"],
    }


def plan_rename(user_id: int, source: str, target: str) -> Dict:
    """Compute a rename/merge plan from live entity_tag + authoring state.

    Does not mutate. Returns mode/carriers/files/blockers/plan_hash. Files are
    note content_keys only; the CLI computes the on-disk rewrite and blockers.
    """
    with get_db() as session:
        return _public_plan(_build_rename_plan(session, user_id, source, target))


def _lock_authoring_row(session, user_id: int, entity_type: str, entity_id: str):
    """Lock one authoring carrier row; map a missing row to TagRenameConflict.

    populate_existing is required because `_build_rename_plan` may already have
    the same identity in this session: a plain FOR UPDATE would return the stale
    cached object and the exact-value check would miss a concurrent commit.
    """
    from sqlalchemy.orm.exc import NoResultFound

    try:
        if entity_type == "todo":
            return (
                session.query(TodoEntity)
                .filter_by(user_id=user_id, todo_id=entity_id)
                .execution_options(populate_existing=True)
                .with_for_update()
                .one()
            )
        if entity_type == "note":
            return (
                session.query(NoteEntity)
                .filter(
                    NoteEntity.user_id == user_id,
                    NoteEntity.note_id == entity_id,
                    NoteEntity.deleted_at.is_(None),
                )
                .execution_options(populate_existing=True)
                .with_for_update()
                .one()
            )
        if entity_type == "entity":
            return (
                session.query(EntityEntity)
                .filter_by(user_id=user_id, entity_id=entity_id)
                .execution_options(populate_existing=True)
                .with_for_update()
                .one()
            )
    except NoResultFound as exc:
        raise TagRenameConflict(
            f"{entity_type} {entity_id} changed since the plan was built"
        ) from exc
    raise TagRenameConflict(f"unsupported authoring type {entity_type!r}")


def _lock_projection_row(session, user_id: int, row_id: int, expected_from: str):
    """Lock one entity_tag row and assert it still holds the planned source.

    populate_existing refreshes attributes even when the row is already in this
    session's identity map from plan construction.
    """
    from sqlalchemy.orm.exc import NoResultFound

    try:
        row = (
            session.query(EntityTagEntity)
            .filter_by(id=row_id, user_id=user_id)
            .execution_options(populate_existing=True)
            .with_for_update()
            .one()
        )
    except NoResultFound as exc:
        raise TagRenameConflict(
            f"entity_tag row for {expected_from!r} changed since the plan was built"
        ) from exc
    if row.tag != expected_from:
        raise TagRenameConflict(
            f"entity_tag for {row.entity_type}/{row.entity_id} changed since the plan was built"
        )
    return row


def _verify_after_apply(session, user_id: int, plan: Dict) -> None:
    source = plan["source"]
    leftover = (
        session.query(EntityTagEntity.id)
        .filter_by(user_id=user_id, tag=source)
        .all()
    )
    if leftover:
        raise TagRenameConflict(
            f"entity_tag still has source spelling {source!r} after apply"
        )
    leftover_chat = (
        session.query(ChatEntity.id)
        .filter_by(user_id=user_id, manager_identity=source)
        .first()
    )
    if leftover_chat:
        raise TagRenameConflict(
            f"chat.manager_identity still has source spelling {source!r} after apply"
        )
    if plan.get("manager_chat_conflict"):
        for chat in plan.get("manager_chats", []):
            if not chat["active"]:
                continue
            row = session.query(ChatEntity).filter_by(
                user_id=user_id, chat_id=chat["chat_id"],
            ).one_or_none()
            if row is not None and effective_role(row.role, row.topic) == ROOT_ROLE:
                raise TagRenameConflict(
                    f"source Manager session {chat['chat_id']} is still active after conflict release"
                )

    projected = defaultdict(set)
    carrier_keys = {(c["entity_type"], c["entity_id"]) for c in plan["carriers"]}
    if carrier_keys:
        type_ids: Dict[str, List[str]] = defaultdict(list)
        for etype, eid in carrier_keys:
            type_ids[etype].append(eid)
        for etype, eids in type_ids.items():
            for row in (
                session.query(EntityTagEntity)
                .filter(
                    EntityTagEntity.user_id == user_id,
                    EntityTagEntity.entity_type == etype,
                    EntityTagEntity.entity_id.in_(eids),
                )
                .all()
            ):
                projected[(row.entity_type, row.entity_id)].add(row.tag)

    for carrier in plan["carriers"]:
        etype, eid = carrier["entity_type"], carrier["entity_id"]
        if etype in AUTHORING_TYPES:
            row = _load_authoring_row(session, user_id, etype, eid)
            if row is None:
                raise TagRenameConflict(f"{etype} {eid} missing after apply")
            actual = _authoring_tags(etype, row)
            if actual != carrier["tags_after"]:
                raise TagRenameConflict(
                    f"{etype} {eid}: authoring tags are {actual}, expected {carrier['tags_after']}"
                )
            extras = projected[(etype, eid)] - set(carrier["tags_after"])
            if extras:
                raise TagRenameConflict(
                    f"{etype} {eid}: entity_tag has unexpected {sorted(extras)}"
                )
        missing = set(carrier["tags_after"]) - projected[(etype, eid)]
        if missing:
            raise TagRenameConflict(
                f"{etype} {eid}: entity_tag missing {sorted(missing)}"
            )


def apply_rename(
    user_id: int,
    source: str,
    target: str,
    *,
    plan_hash: str,
) -> Dict:
    """Apply a rename/merge inside one DB transaction.

    Recomputes the plan, refuses on plan_hash mismatch or live drift, locks the
    affected authoring and entity_tag rows, rewrites them, appends one
    todo.history entry per touched todo, and post-verifies. Never deletes a
    carrier or content. Also keeps tag_vocabulary coordinated with the new
    identity: registers `target`, then retires `source`'s vocabulary row once
    entity_tag no longer holds it. Bound chat Manager rows move to `target` in
    the same transaction (historical rows included); when both sides have an
    active Manager session, the target stays active and the source is archived.
    """
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm.exc import NoResultFound

    if not isinstance(plan_hash, str) or not plan_hash:
        raise TagRenameError("plan_hash is required")

    with get_db() as session:
        try:
            vocabulary_repo.lock_owner(session, user_id)
            plan = _build_rename_plan(session, user_id, source, target)
            if plan["blockers"]:
                raise TagRenameConflict(f"rename blocked: {plan['blockers']}")
            if plan["plan_hash"] != plan_hash:
                raise TagRenameConflict(
                    "plan_hash mismatch; re-run dry-run and apply the fresh plan"
                )

            if not plan["source_exists"]:
                return _public_plan(plan)

            source_chat_rows = (
                session.query(ChatEntity)
                .filter_by(user_id=user_id, manager_identity=source)
                .order_by(ChatEntity.chat_id)
                .execution_options(populate_existing=True)
                .with_for_update()
                .all()
            )
            actual_manager_chats = [
                {
                    "chat_id": row.chat_id,
                    "active": effective_role(row.role, row.topic) == ROOT_ROLE,
                }
                for row in source_chat_rows
            ]
            if actual_manager_chats != plan["manager_chats"]:
                raise TagRenameConflict("Manager sessions changed since the plan was built")
            target_active_rows = (
                session.query(ChatEntity)
                .filter(
                    ChatEntity.user_id == user_id,
                    effective_role_expr(ROOT_ROLE),
                    _active_chat_identity_clause(target),
                )
                .order_by(ChatEntity.chat_id)
                .execution_options(populate_existing=True)
                .with_for_update()
                .all()
            )
            actual_conflict = bool(target_active_rows) and any(
                chat["active"] for chat in actual_manager_chats
            )
            if actual_conflict != plan["manager_chat_conflict"]:
                raise TagRenameConflict("Manager sessions changed since the plan was built")

            by_type = defaultdict(dict)
            for carrier in plan["carriers"]:
                by_type[carrier["entity_type"]][carrier["entity_id"]] = carrier

            now, now_unix = get_utc_iso8601_timestamp(), get_unix_timestamp()
            private_ops = plan["_projection_ops"]

            # Register the target vocabulary identity before any other pending
            # write exists in this session: ensure() may use a nested SAVEPOINT
            # (SQLite) whose flush would otherwise sweep up unrelated pending
            # authoring/entity_tag changes below and roll them back together
            # with a spurious vocabulary race.
            vocabulary_repo.ensure(session, user_id, target)
            session.flush()
            source_vocab_row = vocabulary_repo.find_row(session, user_id, source)
            target_vocab_row = vocabulary_repo.find_row(session, user_id, target)
            source_parent_id = (
                source_vocab_row.parent_id if source_vocab_row is not None else None
            )

            # Lock every affected authoring + projection row before mutating so a
            # concurrent writer cannot slip a change past the exact-value check.
            for todo_id, carrier in by_type["todo"].items():
                row = _lock_authoring_row(session, user_id, "todo", todo_id)
                if _tags_of(row.tags) != carrier["tags_before"]:
                    raise TagRenameConflict(
                        f"todo {todo_id} tags changed since the plan was built"
                    )
                row.tags = list(carrier["tags_after"])
                history = list(row.history or [])
                history.append({
                    "timestamp": now,
                    "unix_timestamp": now_unix,
                    "action": "updated",
                    "note": f"changed: tags={carrier['tags_after']!r}",
                })
                row.history = history
                flag_modified(row, "history")
                flag_modified(row, "tags")

            for note_id, carrier in by_type["note"].items():
                row = _lock_authoring_row(session, user_id, "note", note_id)
                fm = dict(row.front_matter or {})
                if _tags_of(fm.get("tags")) != carrier["tags_before"]:
                    raise TagRenameConflict(
                        f"note {note_id} front matter changed since the plan was built"
                    )
                fm["tags"] = list(carrier["tags_after"])
                row.front_matter = fm
                flag_modified(row, "front_matter")

            for entity_id, carrier in by_type["entity"].items():
                row = _lock_authoring_row(session, user_id, "entity", entity_id)
                fm = dict(row.front_matter or {})
                if _tags_of(fm.get("tags")) != carrier["tags_before"]:
                    raise TagRenameConflict(
                        f"entity {entity_id} front matter changed since the plan was built"
                    )
                fm["tags"] = list(carrier["tags_after"])
                row.front_matter = fm
                flag_modified(row, "front_matter")

            for item in private_ops["deletes"]:
                row = _lock_projection_row(session, user_id, item["id"], item["from"])
                session.delete(row)
            # Flush deletes before updates/inserts so the unique constraint cannot
            # reject a carrier whose source row is being removed and re-added under
            # another spelling in the same transaction.
            session.flush()

            for item in private_ops["updates"]:
                row = _lock_projection_row(session, user_id, item["id"], item["from"])
                row.tag = item["to"]
            session.flush()

            for item in private_ops["inserts"]:
                session.add(EntityTagEntity(
                    user_id=user_id,
                    entity_type=item["entity_type"],
                    entity_id=item["entity_id"],
                    tag=item["to"],
                ))
            session.flush()

            for row, chat in zip(source_chat_rows, plan["manager_chats"], strict=True):
                row.manager_identity = target
                if actual_conflict and chat["active"]:
                    row.role = None
                    if row.topic == ROOT_ROLE:
                        row.topic = "manager-archived"
            session.flush()

            # Migrate the vocabulary hierarchy with the identity: source's
            # children move under target, and a new or parentless target adopts
            # source's parent (todo 5048). The plan blocker/plan_hash gate
            # rejects parent conflicts and cycles before this point.
            if source_vocab_row is not None and target_vocab_row is not None:
                if target_vocab_row.parent_id == source_vocab_row.id:
                    target_vocab_row.parent_id = source_parent_id
                elif (
                    target_vocab_row.parent_id is None
                    and source_parent_id != target_vocab_row.id
                ):
                    target_vocab_row.parent_id = source_parent_id
                for child in session.query(TagVocabularyEntity).filter_by(
                    user_id=user_id, parent_id=source_vocab_row.id,
                ).all():
                    if child.id != target_vocab_row.id:
                        child.parent_id = target_vocab_row.id
                session.flush()

            _verify_after_apply(session, user_id, plan)

            # The source spelling is retired: entity_tag holds none of it after
            # a verified rename/merge, so its vocabulary identity should not
            # linger as a duplicate zero-use row of the tag it was just folded
            # into or renamed to.
            if source_vocab_row is not None:
                session.delete(source_vocab_row)
                session.flush()
            _verify_hierarchy(session, user_id)
        except TagRenameConflict:
            raise
        except (NoResultFound, IntegrityError) as exc:
            raise TagRenameConflict(
                "tag rename conflicted with a concurrent change; re-run dry-run"
            ) from exc

        return _public_plan(plan)
