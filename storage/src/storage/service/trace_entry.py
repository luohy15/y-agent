"""Derive a trace's entry chat from its chats (todo 5203).

The stored `handle_chat` pointer is retired. Awaiting opens the newest leader
chat; other statuses open the newest chat that is a leader or needs attention,
falling back to the newest chat on the trace.
"""

from storage.role import COORDINATOR_ROLE


def resolve_entry_chat(chats, todo_status=None):
    """Pick the entry chat from newest-first trace chat summaries."""
    if not chats:
        return None
    if todo_status == "awaiting":
        leader = next((chat for chat in chats if chat.role == COORDINATOR_ROLE), None)
        return leader or chats[0]
    eligible = next(
        (chat for chat in chats if chat.role == COORDINATOR_ROLE or chat.needs_attention),
        None,
    )
    return eligible or chats[0]
