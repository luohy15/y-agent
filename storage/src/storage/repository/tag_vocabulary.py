"""Function-based tag_vocabulary repository.

tag_vocabulary is a durable, owner-scoped canonical tag registry keyed by
(user_id, tag) (todo 3290). Unlike entity_tag (a usage projection), a row
here can exist with zero uses. `ensure()` is the session-scoped, race-safe
upsert for explicit creation and coordinated rename only. Membership writers
validate existing vocabulary under the same owner lock; they never register it.
"""

from typing import Tuple

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError

from storage.database.base import get_db
from storage.entity.chat import ChatEntity
from storage.entity.tag_vocabulary import TagVocabularyEntity
from storage.entity.entity_tag import EntityTagEntity


class TagVocabularyConflict(ValueError):
    """Vocabulary retirement was rejected because raw memberships still exist."""


def lock_owner(session, user_id: int) -> None:
    """Serialize vocabulary retirement and membership writers until commit.

    PostgreSQL two-integer advisory namespace 3397 is reserved for tag owners;
    the second key is the internal owner ID. SQLite is for outcome tests only.
    Call before membership/existence reads, not merely before inserting rows.
    """
    if session.bind.dialect.name == "postgresql":
        session.execute(
            text("SELECT pg_advisory_xact_lock(3397, :owner_id)"),
            {"owner_id": user_id},
        )


def delete_empty(user_id: int, tag: str) -> None:
    """Delete only an existing, unused exact vocabulary spelling for this owner."""
    with get_db() as session:
        lock_owner(session, user_id)
        from storage.crypto.query import match_bidx
        row = session.query(TagVocabularyEntity).filter(
            TagVocabularyEntity.user_id == user_id,
            match_bidx(session, user_id, TagVocabularyEntity.tag, TagVocabularyEntity.tag_bidx, "tag", tag),
        ).first()
        if row is None:
            raise LookupError("Tag is not in the vocabulary")
        if session.query(EntityTagEntity.id).filter(
            EntityTagEntity.user_id == user_id,
            match_bidx(session, user_id, EntityTagEntity.tag, EntityTagEntity.tag_bidx, "tag", tag),
        ).first():
            raise TagVocabularyConflict("Tag still has associated carriers")
        if session.query(ChatEntity.id).filter_by(
            user_id=user_id, manager_identity=tag,
        ).first():
            raise TagVocabularyConflict("Tag is still bound to chat Manager sessions")
        session.delete(row)


def ensure(session, user_id: int, tag: str) -> bool:
    """Insert a vocabulary row for (user_id, tag) if missing. Returns True if created.

    Session-scoped: callers already inside a transaction pass their own
    session so this registers atomically with their own write. Race-safe via
    ON CONFLICT DO NOTHING on PostgreSQL; SQLite (tests) uses a nested
    savepoint and catches the IntegrityError instead, since SQLite lacks a
    portable multi-column upsert through this SQLAlchemy version pin.
    """
    lock_owner(session, user_id)
    from storage.crypto.query import active
    if active(session, user_id):
        from storage.crypto.tenant import blind_for_user
        token = blind_for_user(session, user_id, "tag", tag)
        existing = session.query(TagVocabularyEntity.id).filter_by(user_id=user_id, tag_bidx=token).first()
        if existing:
            return False
        session.add(TagVocabularyEntity(user_id=user_id, tag=tag))
        session.flush()
        return True
    table = TagVocabularyEntity.__table__
    if session.bind.dialect.name == "postgresql":
        statement = pg_insert(table).values(user_id=user_id, tag=tag).on_conflict_do_nothing(
            index_elements=("user_id", "tag")
        ).returning(table.c.id)
        return session.execute(statement).scalar_one_or_none() is not None
    try:
        with session.begin_nested():
            session.add(TagVocabularyEntity(user_id=user_id, tag=tag))
            session.flush()
        return True
    except IntegrityError:
        return False


def create(user_id: int, tag: str) -> Tuple[str, bool]:
    """Idempotently register one canonical tag in its own transaction.

    `tag` must already be normalized and syntax-validated by the caller
    (storage.service.tag.create_vocabulary); this function only owns the
    uniqueness race. Returns (tag, created).
    """
    with get_db() as session:
        created = ensure(session, user_id, tag)
        return tag, created
