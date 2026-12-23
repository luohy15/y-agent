"""Function-based chat-todo link repository (todo 4988)."""

from contextlib import nullcontext
from typing import Dict, List
from sqlalchemy.exc import IntegrityError
from storage.entity.chat import ChatEntity
from storage.entity.chat_todo_link import ChatTodoLinkEntity
from storage.database.base import get_db
from storage.role import effective_role


def _db(session=None):
    return nullcontext(session) if session is not None else get_db()


def create(user_id: int, chat_id: str, todo_id: str, matched_by: str, *, session=None) -> bool:
    """Insert a chat-todo link. Returns True if created, False if duplicate."""
    with _db(session) as db:
        try:
            with db.begin_nested():
                entity = ChatTodoLinkEntity(
                    user_id=user_id, chat_id=chat_id, todo_id=todo_id, matched_by=matched_by,
                )
                db.add(entity)
                db.flush()
            return True
        except IntegrityError:
            return False


def list_by_todo(user_id: int, todo_id: str, *, session=None) -> List[ChatTodoLinkEntity]:
    """Return chat-todo link rows associated with a todo."""
    with _db(session) as db:
        return (
            db.query(ChatTodoLinkEntity)
            .filter_by(user_id=user_id, todo_id=todo_id)
            .order_by(ChatTodoLinkEntity.id.asc())
            .all()
        )


def list_by_chat(user_id: int, chat_id: str, *, session=None) -> List[ChatTodoLinkEntity]:
    """Return chat-todo link rows associated with a chat."""
    with _db(session) as db:
        return (
            db.query(ChatTodoLinkEntity)
            .filter_by(user_id=user_id, chat_id=chat_id)
            .order_by(ChatTodoLinkEntity.id.asc())
            .all()
        )


def list_linked_chats(user_id: int, todo_id: str, *, session=None) -> List[Dict]:
    """Return linked chats (chat row fields + matched_by) for one todo."""
    with _db(session) as db:
        rows = (
            db.query(ChatEntity, ChatTodoLinkEntity.matched_by, ChatTodoLinkEntity.id)
            .join(
                ChatTodoLinkEntity,
                (ChatEntity.user_id == ChatTodoLinkEntity.user_id)
                & (ChatEntity.chat_id == ChatTodoLinkEntity.chat_id),
            )
            .filter(ChatTodoLinkEntity.user_id == user_id, ChatTodoLinkEntity.todo_id == todo_id)
            .order_by(ChatTodoLinkEntity.id.asc())
            .all()
        )
        return [
            {
                "chat_id": chat.chat_id,
                "title": chat.title or "",
                "topic": chat.topic or "",
                "role": effective_role(chat.role, chat.topic) or "",
                "skill": chat.skill or "",
                "backend": chat.backend or "",
                "bot_name": chat.bot_name or "",
                "origin": chat.origin,
                "json_content": chat.json_content,
                "matched_by": matched_by,
            }
            for chat, matched_by, _link_id in rows
        ]
