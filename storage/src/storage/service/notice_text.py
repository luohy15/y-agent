"""Localized user-facing notices outside the todo awaiting / fault path.

Maintenance paths (handoff, share, reminder, routine failure, inbound route and
media placeholders) render their sentences from this catalog in the recipient's
`user_preference.language`. An unknown language falls back to English per
sentence. Ids, outcome tokens and raw error text are evidence and are passed
through untranslated.
"""

from typing import Any

from storage.service.user_preference import DEFAULT_LANGUAGE

_NOTICES = {
    "en": {
        "handoff": (
            "Chat {chat_id}{trace} is at {percent} of its {limit}-token "
            "resume limit ({tokens} prompt tokens used). Hand off before the chat "
            "reaches the limit; from that point every message is refused as "
            "read-only. Continue in a new chat:\n{command}"
        ),
        "share": "{who} shared a todo with you: {name}",
        "share_unknown_owner": "Someone",
        "share_unknown_todo": "a todo",
        "reminder": "\U0001f514 Reminder: {title}",
        "routine_failure": "\u26a0\ufe0f routine '{name}' failed: {error}",
        "route_chat_not_found": "chat /chat {chat_id} not found",
        "tag_usage": "Usage: /{tag} <message>",
        "tag_unknown": "Unknown tag /{tag}. Register it first: y tag create {tag}",
        "tag_reserved_general": "Tag 'general' is reserved. Send without a prefix for the general Manager.",
        "media_image": "Please look at this image",
        "media_file": "Please look at this file",
        "sla_title": "Todo SLA",
        "sla_overdue": "Overdue: renew or archive",
        "sla_today": "Due today",
    },
    "zhs": {
        "handoff": (
            "会话 {chat_id}{trace} 已用到恢复上限（{limit} tokens）的 "
            "{percent}（已用 {tokens} prompt tokens）。请在到达上限前"
            "交接；到上限后每条消息都会被拒绝为只读。请换一个新会话继续：\n"
            "{command}"
        ),
        "share": "{who} 与你分享了一个 todo：{name}",
        "share_unknown_owner": "有人",
        "share_unknown_todo": "一个 todo",
        "reminder": "\U0001f514 提醒: {title}",
        "routine_failure": "\u26a0\ufe0f routine '{name}' 失败: {error}",
        "route_chat_not_found": "会话 /chat {chat_id} 不存在",
        "tag_usage": "用法: /{tag} <message>",
        "tag_unknown": "未知 tag /{tag}。请先注册: y tag create {tag}",
        "tag_reserved_general": "tag 'general' 为保留词。发给 general Manager 请不要加前缀。",
        "media_image": "请看这张图片",
        "media_file": "请看这个文件",
        "sla_title": "Todo SLA",
        "sla_overdue": "已逾期：续期或归档",
        "sla_today": "今天到期",
    },
}


def notice(key: str, language: str = DEFAULT_LANGUAGE, **values: Any) -> str:
    """Render one catalog sentence; a missing language falls back to English."""
    catalog = _NOTICES.get(language) or _NOTICES[DEFAULT_LANGUAGE]
    template = catalog.get(key) or _NOTICES[DEFAULT_LANGUAGE][key]
    return template.format(**values)
