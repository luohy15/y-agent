"""Function-based note repository."""

from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Dict, List, Optional
from sqlalchemy import or_
from storage.entity.note import NoteEntity
from storage.entity.entity_tag import EntityTagEntity
from storage.dto.note import Note
from storage.database.base import get_db
from storage.repository import entity_tag as tag_repo
from storage.util import apply_time_filter


def _entity_to_dto(entity: NoteEntity) -> Note:
    return Note(
        note_id=entity.note_id,
        content_key=entity.content_key,
        front_matter=entity.front_matter,
        deleted_at=entity.deleted_at,
        created_at=entity.created_at,
        updated_at=entity.updated_at,
        created_at_unix=entity.created_at_unix,
        updated_at_unix=entity.updated_at_unix,
    )


def list_notes(
    user_id: int,
    limit: int = 50,
    offset: int = 0,
    include_deleted: bool = False,
    tag: Optional[str] = None,
    on: Optional[str] = None,
    from_: Optional[str] = None,
    to: Optional[str] = None,
    created_on: Optional[str] = None,
    created_from: Optional[str] = None,
    created_to: Optional[str] = None,
    updated_on: Optional[str] = None,
    updated_from: Optional[str] = None,
    updated_to: Optional[str] = None,
) -> List[Note]:
    with get_db() as session:
        query = session.query(NoteEntity).filter_by(user_id=user_id)
        if not include_deleted:
            query = query.filter(NoteEntity.deleted_at.is_(None))
        if tag:
            tagged_ids = session.query(EntityTagEntity.entity_id).filter(
                EntityTagEntity.user_id == user_id,
                EntityTagEntity.entity_type == "note",
                tag_repo.family_tag_clause(session, user_id, tag),
            )
            query = query.filter(NoteEntity.note_id.in_(tagged_ids))
        query = apply_time_filter(query, NoteEntity.updated_at, on=on, from_=from_, to=to)
        query = apply_time_filter(query, NoteEntity.created_at, on=created_on, from_=created_from, to=created_to)
        query = apply_time_filter(query, NoteEntity.updated_at, on=updated_on, from_=updated_from, to=updated_to)
        rows = (
            query.order_by(NoteEntity.updated_at_unix.desc())
            .offset(offset)
            .limit(limit)
            .all()
        )
        return [_entity_to_dto(r) for r in rows]


def get_note(user_id: int, note_id: str, include_deleted: bool = False) -> Optional[Note]:
    with get_db() as session:
        query = session.query(NoteEntity).filter_by(user_id=user_id, note_id=note_id)
        if not include_deleted:
            query = query.filter(NoteEntity.deleted_at.is_(None))
        entity = query.first()
        if not entity:
            return None
        return _entity_to_dto(entity)


def get_note_by_content_key(user_id: int, content_key: str, include_deleted: bool = False) -> Optional[Note]:
    with get_db() as session:
        query = session.query(NoteEntity).filter_by(user_id=user_id, content_key=content_key)
        if not include_deleted:
            query = query.filter(NoteEntity.deleted_at.is_(None))
        entity = query.first()
        if not entity:
            return None
        return _entity_to_dto(entity)


def list_notes_at_path(user_id: int, content_key: str) -> List[Note]:
    """Live notes whose content_key equals `content_key` or lives under it.

    Used by the filetree rename guard: renaming a path is refused while any
    note still points at it. Selects only the plaintext id/path columns so a
    tenant node without the master key can run the guard without decrypting
    ``front_matter``. `_`/`%` are legal filename characters and SQL LIKE
    wildcards, so the prefix is escaped before the descendant match.
    """
    escaped = content_key.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    with get_db() as session:
        rows = (
            session.query(NoteEntity.note_id, NoteEntity.content_key)
            .filter(
                NoteEntity.user_id == user_id,
                NoteEntity.deleted_at.is_(None),
                or_(
                    NoteEntity.content_key == content_key,
                    NoteEntity.content_key.like(escaped + "/%", escape="\\"),
                ),
            )
            .all()
        )
        return [Note(note_id=note_id, content_key=key) for note_id, key in rows]


def get_notes_by_ids(
    user_id: int, note_ids: List[str], include_deleted: bool = False, *, session=None
) -> List[Note]:
    if not note_ids:
        return []
    with (nullcontext(session) if session is not None else get_db()) as db:
        query = (
            db.query(NoteEntity)
            .filter(NoteEntity.user_id == user_id, NoteEntity.note_id.in_(note_ids))
        )
        if not include_deleted:
            query = query.filter(NoteEntity.deleted_at.is_(None))
        rows = query.all()
        return [_entity_to_dto(r) for r in rows]


def find_tag_rows_by_ids(user_id: int, note_ids: List[str]) -> Dict[str, Dict]:
    """Column-projected live-note tag hydration (v65): {note_id: {id, title, ...}}."""
    if not note_ids:
        return {}
    with get_db() as session:
        rows = (
            session.query(
                NoteEntity.note_id,
                NoteEntity.content_key,
                NoteEntity.created_at,
                NoteEntity.updated_at,
            )
            .filter(
                NoteEntity.user_id == user_id,
                NoteEntity.note_id.in_(note_ids),
                NoteEntity.deleted_at.is_(None),
            )
            .all()
        )
        return {
            note_id: {
                "id": note_id,
                "title": content_key,
                "created_at": created_at,
                "updated_at": updated_at,
            }
            for note_id, content_key, created_at, updated_at in rows
        }


def save_note(user_id: int, note: Note) -> Note:
    """Upsert a note by user_id + note_id."""
    with get_db() as session:
        if note.front_matter is not None:
            tags = tag_repo.require_known_tags(session, user_id, note.front_matter.get("tags"))
            note.front_matter = {**note.front_matter, "tags": tags}
            tag_repo.sync_tags_locked(session, user_id, "note", note.note_id, tags)
        entity = session.query(NoteEntity).filter_by(user_id=user_id, note_id=note.note_id).first()
        if entity:
            entity.content_key = note.content_key
            if note.front_matter is not None:
                entity.front_matter = note.front_matter
            session.flush()
            return _entity_to_dto(entity)
        else:
            entity = NoteEntity(
                user_id=user_id,
                note_id=note.note_id,
                content_key=note.content_key,
                front_matter=note.front_matter,
            )
            session.add(entity)
            session.flush()
            return _entity_to_dto(entity)


def delete_note(user_id: int, note_id: str) -> bool:
    """Soft-delete: set deleted_at=now. Idempotent; returns False only if not found."""
    with get_db() as session:
        entity = session.query(NoteEntity).filter_by(user_id=user_id, note_id=note_id).first()
        if not entity:
            return False
        if entity.deleted_at is None:
            entity.deleted_at = datetime.now(timezone.utc).isoformat()
            session.flush()
        return True
