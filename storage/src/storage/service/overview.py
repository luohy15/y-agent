"""Read-only global trace overview (todo 4699).

Builds four bounded summaries from existing todo / chat / chat_wakeup rows:
recently active traces, the awaiting queue, recently touched chats, and active
traces that look stuck. No storage of its own, no writes, no background job.
"""

import re
from typing import List, Optional

from storage.repository import chat as chat_repo
from storage.repository import todo as todo_repo
from storage.service.trace_entry import resolve_entry_chat
from storage.service.todo_history import awaiting_notice, latest_progress, summarize
from storage.util import get_unix_timestamp

PROGRESS_CAP = 120
NOTICE_CAP = 160
MAX_LIMIT = 30
DEFAULT_LIMIT = 6
DEFAULT_SINCE = "24h"
DEFAULT_STALE = "6h"
VALID_STATUSES = ("pending", "active", "awaiting")
# Chat rows scanned for the active-trace chat merge and the recent-chat section.
CHAT_TRACE_SCAN = 200
# Awaiting rows scanned so the `waiting_since` order covers the whole queue.
AWAITING_SCAN = 200

_WINDOW_RE = re.compile(r"(\d+)([mhd])")
_WINDOW_MS = {"m": 60_000, "h": 3_600_000, "d": 86_400_000}


def parse_window(value: Optional[str]) -> Optional[int]:
    """Parse `<N>{m,h,d}` into milliseconds; None means invalid or non-positive."""
    if not isinstance(value, str):
        return None
    match = _WINDOW_RE.fullmatch(value.strip())
    if not match:
        return None
    amount = int(match.group(1))
    if amount <= 0:
        return None
    return amount * _WINDOW_MS[match.group(2)]


def _last_activity(todo, chat_last: int) -> int:
    return max(int(todo.updated_at_unix or 0), int(chat_last or 0))


def _trace_item(todo, history, last_activity: int) -> dict:
    progress_unix, progress_text = latest_progress(history)
    if progress_text is None:
        progress_unix = todo.updated_at_unix
        progress_text = todo.progress
    return {
        "todo_id": todo.todo_id,
        "name": todo.name or "",
        "status": todo.status,
        "leader_chat": todo.leader_chat,
        "progress_unix": progress_unix,
        "progress_summary": summarize(progress_text, PROGRESS_CAP) if progress_text else "",
        "last_activity_unix": last_activity,
    }


def _awaiting_item(todo, waiting_since: Optional[int], note: Optional[str],
                   entry_chat: Optional[str]) -> dict:
    return {
        "todo_id": todo.todo_id,
        "name": todo.name or "",
        "handle_chat": entry_chat,
        "waiting_since_unix": waiting_since or todo.updated_at_unix,
        "note_summary": summarize(note, NOTICE_CAP) if note else "",
    }


def _awaiting_entry_chat(user_id: int, todo_id: str) -> Optional[str]:
    chats = chat_repo.find_chats_by_trace_id(user_id, todo_id)
    entry = resolve_entry_chat(chats, "awaiting")
    return entry.chat_id if entry is not None else None


def _active_rows(user_id: int, wanted: List[str], since_cutoff: int, limit: int,
                 recent_chats: List[dict]) -> tuple[List[tuple], bool]:
    """Merge recent todos with recent chat traces, then rank by last activity."""
    todo_candidates = todo_repo.list_overview_todos(
        user_id, wanted, since_cutoff, limit + 1,
    )
    merged_ids = [todo.todo_id for todo in todo_candidates]
    seen = set(merged_ids)
    for chat in recent_chats:
        trace_id = chat.get("trace_id")
        if trace_id and trace_id not in seen:
            seen.add(trace_id)
            merged_ids.append(trace_id)

    candidates = todo_repo.list_overview_todos_by_ids(user_id, merged_ids, wanted)
    chat_last = chat_repo.trace_last_activity(
        user_id, [todo.todo_id for todo in candidates],
    ) if candidates else {}
    rows = [
        (todo, _last_activity(todo, chat_last.get(todo.todo_id, 0)))
        for todo in candidates
    ]
    rows = [row for row in rows if row[1] >= since_cutoff]
    rows.sort(key=lambda row: row[1], reverse=True)
    has_more = (
        len(rows) > limit
        or len(todo_candidates) > limit
        or len(recent_chats) >= CHAT_TRACE_SCAN
    )
    return rows[:limit], has_more


def build_overview(
    user_id: int,
    since_ms: int,
    limit: int,
    statuses: List[str],
    stale_ms: int,
    now_ms: Optional[int] = None,
) -> dict:
    """Build the four overview sections plus per-section `has_more` flags.

    `statuses` filters only the active-trace section; the awaiting queue and the
    stuck check always cover their own statuses.
    """
    now_ms = get_unix_timestamp() if now_ms is None else now_ms
    limit = min(max(int(limit), 1), MAX_LIMIT)
    wanted = [status for status in (statuses or []) if status in VALID_STATUSES] or ["active"]
    since_cutoff = now_ms - since_ms
    stale_cutoff = now_ms - stale_ms

    recent_chats = chat_repo.list_recent_chats(user_id, since_cutoff, CHAT_TRACE_SCAN)
    traces, traces_more = _active_rows(
        user_id, wanted, since_cutoff, limit, recent_chats,
    )

    awaiting_candidates = todo_repo.list_awaiting_todos(user_id, AWAITING_SCAN)
    awaiting_histories = todo_repo.list_histories(
        user_id, [todo.todo_id for todo in awaiting_candidates],
    ) if awaiting_candidates else {}
    awaiting_rows = []
    for todo in awaiting_candidates:
        waiting_since, note = awaiting_notice(awaiting_histories.get(todo.todo_id) or [])
        awaiting_rows.append((todo, waiting_since or todo.updated_at_unix, note))
    awaiting_rows.sort(key=lambda row: (row[1] is None, row[1] or 0))
    awaiting = awaiting_rows[:limit]
    awaiting_more = len(awaiting_candidates) > limit

    stuck_candidates = todo_repo.list_stuck_todos(
        user_id, stale_cutoff, now_ms, limit + 1,
    )
    stuck_chat_last = chat_repo.trace_last_activity(
        user_id, [todo.todo_id for todo in stuck_candidates],
    ) if stuck_candidates else {}
    stuck_rows = sorted(
        [(todo, _last_activity(todo, stuck_chat_last.get(todo.todo_id, 0)))
         for todo in stuck_candidates],
        key=lambda row: row[1],
    )[:limit]
    stuck_more = len(stuck_candidates) > limit

    chats = recent_chats[:limit]
    chats_more = len(recent_chats) > limit

    selected_ids = (
        [todo.todo_id for todo, _last in traces]
        + [todo.todo_id for todo, _last in stuck_rows]
    )
    histories = todo_repo.list_histories(user_id, selected_ids) if selected_ids else {}

    return {
        "generated_at_unix": now_ms,
        "since_ms": since_ms,
        "stale_ms": stale_ms,
        "limit": limit,
        "traces": [_trace_item(todo, histories.get(todo.todo_id) or [], last)
                   for todo, last in traces],
        "awaiting": [
            _awaiting_item(todo, waiting_since, note,
                           _awaiting_entry_chat(user_id, todo.todo_id))
            for todo, waiting_since, note in awaiting
        ],
        "chats": chats,
        "stuck": [_trace_item(todo, histories.get(todo.todo_id) or [], last)
                  for todo, last in stuck_rows],
        "has_more": {
            "traces": traces_more,
            "awaiting": awaiting_more,
            "chats": chats_more,
            "stuck": stuck_more,
        },
    }
