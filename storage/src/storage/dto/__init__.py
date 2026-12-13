"""Data Transfer Objects (dataclass DTOs) split by domain."""

from storage.dto.bot import (
    BotConfig,
    DEFAULT_OPENROUTER_CONFIG,
    effective_openrouter_config,
    _throughput_enabled,
    normalize_openrouter_config,
    provider_prefs,
    service_tier_pref,
    strip_nitro,
    routing_pinned,
    dsh_openrouter_routing,
)
from storage.dto.vm import VmConfig
from storage.dto.chat import ContentPart, Message, Chat, trailing_user_messages
from storage.dto.todo import TodoHistoryEntry, Todo
from storage.dto.calendar_event import CalendarEvent
from storage.dto.link import Link, LinkActivity, LinkSummary
from storage.dto.note import Note
from storage.dto.email import Email
from storage.dto.dev_worktree import DevWorktreeHistoryEntry, DevWorktree
from storage.dto.reminder import Reminder
from storage.dto.routine import Routine
from storage.dto.rss_feed import RssFeed
from storage.dto.user_preference import UserPreference
from storage.dto.english_correction import EnglishCorrection
from storage.dto.english_word import EnglishWord

__all__ = [
    "BotConfig", "DEFAULT_OPENROUTER_CONFIG",
    "effective_openrouter_config", "_throughput_enabled",
    "normalize_openrouter_config", "provider_prefs", "service_tier_pref",
    "strip_nitro", "routing_pinned", "dsh_openrouter_routing",
    "VmConfig",
    "ContentPart", "Message", "Chat", "trailing_user_messages",
    "TodoHistoryEntry", "Todo",
    "CalendarEvent",
    "Link", "LinkActivity", "LinkSummary",
    "Note",
    "Email",
    "DevWorktreeHistoryEntry", "DevWorktree",
    "Reminder",
    "Routine",
    "RssFeed",
    "UserPreference",
    "EnglishCorrection",
    "EnglishWord",
]
