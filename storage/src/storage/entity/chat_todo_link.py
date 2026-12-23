from sqlalchemy import Column, Integer, String, ForeignKey, ForeignKeyConstraint, UniqueConstraint, Index
from .base import Base
from storage.util import get_utc_iso8601_timestamp


class ChatTodoLinkEntity(Base):
    """Explicit link from an imported archive chat to a todo (todo 4988).

    Kept separate from `chat.trace_id` so linked archive chats never enter the
    dispatch/trace spine (share, watchdog, phase worker, list --trace-id).
    """

    __tablename__ = "chat_todo_link"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    chat_id = Column(String, nullable=False)
    todo_id = Column(String, nullable=False)
    matched_by = Column(String, nullable=False)
    created_at = Column(String, default=get_utc_iso8601_timestamp)

    __table_args__ = (
        UniqueConstraint("user_id", "chat_id", "todo_id", name="uq_chat_todo_link"),
        ForeignKeyConstraint(
            ["user_id", "chat_id"],
            ["chat.user_id", "chat.chat_id"],
            ondelete="CASCADE",
            name="fk_chat_todo_link_chat",
        ),
        Index("ix_chat_todo_link_user_todo", "user_id", "todo_id"),
        Index("ix_chat_todo_link_user_chat", "user_id", "chat_id"),
    )
