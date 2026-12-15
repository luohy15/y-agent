"""Function-based note-todo relation repository."""

from contextlib import nullcontext
from typing import List, Optional, Tuple
from sqlalchemy.exc import IntegrityError
from storage.entity.note_todo_relation import NoteTodoRelationEntity
from storage.database.base import get_db


def _db(session=None):
    return nullcontext(session) if session is not None else get_db()


def create_relation(user_id: int, note_id: str, todo_id: str, *, session=None) -> bool:
    """Insert a note-todo relation. Returns True if created, False if duplicate."""
    with _db(session) as db:
        try:
            with db.begin_nested():
                entity = NoteTodoRelationEntity(user_id=user_id, note_id=note_id, todo_id=todo_id)
                db.add(entity)
                db.flush()
            return True
        except IntegrityError:
            return False


def delete_relation(user_id: int, note_id: str, todo_id: str, *, session=None) -> bool:
    """Delete a relation. Returns True if deleted, False if not found."""
    with _db(session) as db:
        entity = db.query(NoteTodoRelationEntity).filter_by(
            user_id=user_id, note_id=note_id, todo_id=todo_id
        ).first()
        if not entity:
            return False
        db.delete(entity)
        db.flush()
        return True


def list_by_todo(user_id: int, todo_id: str, *, session=None) -> List[str]:
    """Return list of note_ids associated with a todo."""
    with _db(session) as db:
        rows = db.query(NoteTodoRelationEntity.note_id).filter_by(
            user_id=user_id, todo_id=todo_id
        ).all()
        return [r.note_id for r in rows]


def list_by_note(user_id: int, note_id: str, *, session=None) -> List[str]:
    """Return list of todo_ids associated with a note."""
    with _db(session) as db:
        rows = db.query(NoteTodoRelationEntity.todo_id).filter_by(
            user_id=user_id, note_id=note_id
        ).all()
        return [r.todo_id for r in rows]


def list_relations(
    user_id: int, todo_id: Optional[str] = None, *, session=None
) -> List[Tuple[str, str]]:
    """Return (note_id, todo_id) pairs for the user, optionally scoped to a todo."""
    with _db(session) as db:
        query = db.query(
            NoteTodoRelationEntity.note_id, NoteTodoRelationEntity.todo_id
        ).filter_by(user_id=user_id)
        if todo_id is not None:
            query = query.filter(NoteTodoRelationEntity.todo_id == todo_id)
        rows = query.all()
        return [(row.note_id, row.todo_id) for row in rows]
