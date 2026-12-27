"""Read-only trace context summaries for `y todo open` / `y todo get --trace-context`.

Every section is best-effort: a failing lookup degrades to ``unavailable``
instead of aborting the todo open/claim or detail read.
"""

import httpx

from yagent.api_client import api_request


_CONTEXT_ERRORS = (httpx.HTTPError, ValueError, TypeError, AttributeError)


def _text(value) -> str:
    return "" if value is None else str(value)


def _shorten(value, limit: int = 80) -> str:
    text = " ".join(_text(value).split())
    if len(text) > limit:
        return text[: limit - 3] + "..."
    return text


def _append_fields(parts: list, entry: dict, keys) -> None:
    for key in keys:
        value = entry.get(key)
        if value is None or value == "":
            continue
        parts.append(f"{key}={_shorten(value)}")


def render_trace_context(payload: dict) -> str:
    """Render the aggregated trace context payload as plain text."""
    payload = payload or {}
    unavailable = set(payload.get("unavailable") or [])
    lines = ["Trace context:"]
    sections = (
        ("chats", "chats", _chat_line),
        ("worktrees", "worktrees", _worktree_line),
        ("deliveries", "deliveries", _delivery_line),
        ("releases", "releases", _release_line),
    )
    for key, label, render_line in sections:
        lines.append(f"  {label}:")
        if key in unavailable:
            lines.append("    unavailable")
        items = payload.get(key) or []
        if not items:
            if key not in unavailable:
                lines.append("    (none)")
            continue
        for item in items:
            if isinstance(item, dict):
                lines.append(f"    {render_line(item)}")
    return "\n".join(lines)


def _chat_line(chat: dict) -> str:
    parts = [_text(chat.get("chat_id")) or "-"]
    _append_fields(
        parts, chat,
        ("role", "skill", "status", "backend", "bot_name", "title"),
    )
    return " ".join(parts)


def _worktree_line(worktree: dict) -> str:
    parts = [_text(worktree.get("name")) or _text(worktree.get("worktree_path")) or "-"]
    path = worktree.get("worktree_path")
    if path and path != parts[0]:
        parts.append(_text(path))
    _append_fields(parts, worktree, ("branch", "status", "todo_id"))
    return " ".join(parts)


def _delivery_line(delivery: dict) -> str:
    parts = [
        _text(delivery.get("public_id")) or _text(delivery.get("delivery_id")) or "-"
    ]
    _append_fields(
        parts, delivery,
        ("project_key", "feature_key", "status", "revision", "outcome",
         "candidate_sha", "published_sha"),
    )
    return " ".join(parts)


def _release_line(release: dict) -> str:
    parts = [_text(release.get("project_key")) or _text(release.get("project")) or "-"]
    _append_fields(
        parts, release,
        ("kind", "target", "active", "status", "state", "position",
         "owner_chat_id", "owner_trace_id", "queue_length", "waiter_id"),
    )
    return " ".join(parts)


def fetch_trace_context(todo_id: str) -> dict:
    """Fetch trace chats, dev worktree/delivery summary and release summary."""
    payload = {
        "chats": [],
        "worktrees": [],
        "deliveries": [],
        "releases": [],
        "unavailable": [],
    }

    try:
        data = api_request("GET", "/api/trace/chats", params={"trace_id": todo_id}).json()
        if isinstance(data, dict):
            payload["chats"] = data.get("chats") or []
        else:
            payload["unavailable"].append("chats")
    except _CONTEXT_ERRORS:
        payload["unavailable"].append("chats")

    try:
        data = api_request(
            "GET", "/api/module/dev/trace-context", params={"todo": todo_id},
        ).json()
        if not isinstance(data, dict):
            raise ValueError("invalid trace-context payload")
        payload["worktrees"] = data.get("worktrees") or []
        payload["deliveries"] = data.get("deliveries") or []
    except _CONTEXT_ERRORS:
        payload["unavailable"].extend(["worktrees", "deliveries"])

    slots = []
    waiters = []
    slots_ok = True
    waiters_ok = True
    try:
        data = api_request("GET", "/api/dev-release/list", params={"limit": 50}).json()
        slots = data if isinstance(data, list) else []
    except _CONTEXT_ERRORS:
        slots_ok = False
    try:
        data = api_request("GET", "/api/dev-release/waiters", params={"limit": 50}).json()
        waiters = data if isinstance(data, list) else []
    except _CONTEXT_ERRORS:
        waiters_ok = False
    releases = []
    for slot in slots:
        if isinstance(slot, dict) and _text(slot.get("owner_trace_id")) == _text(todo_id):
            releases.append({**slot, "kind": "slot"})
    for waiter in waiters:
        if isinstance(waiter, dict) and _text(waiter.get("trace_id")) == _text(todo_id):
            releases.append({**waiter, "kind": "waiter"})
    payload["releases"] = releases
    if not slots_ok and not waiters_ok:
        payload["unavailable"].append("releases")
    return payload


def trace_context_text(todo_id: str) -> str:
    return render_trace_context(fetch_trace_context(todo_id))
