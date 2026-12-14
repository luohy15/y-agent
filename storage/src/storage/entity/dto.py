"""Backward-compat re-export: all DTOs now live in storage.dto.*"""

from storage.dto import (  # noqa: F401
    BotConfig,
    VmConfig,
    ContentPart, Message, Chat, trailing_user_messages,
    TodoHistoryEntry, Todo,
    CalendarEvent,
    Link, LinkActivity, LinkSummary,
    Note,
    Email,
    Reminder,
    Routine,
    RssFeed,
)
