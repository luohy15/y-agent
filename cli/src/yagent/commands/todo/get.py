from datetime import datetime, timezone

import click
import httpx
from .sla_text import sla_label
from yagent.time_util import ms_to_local, utc_to_local
from yagent.api_client import api_request
from yagent.commands.todo.context import trace_context_text
from yagent.commands.todo.wakeup_text import release_slot_label, runtime_label, wakeup_label


def leader_line(claim: dict) -> str:
    """One compact ownership line. A legacy-marker view keeps a ``(legacy)`` suffix."""
    suffix = " (legacy)" if claim.get("source") == "legacy" else ""
    state = claim.get("state")
    if state == "claimed":
        return f"Leader: claimed by {claim.get('chat_id')} since {claim.get('claimed_at')}{suffix}"
    if state == "released":
        return f"Leader: released{suffix}"
    return f"Leader: free{suffix}"


def _incoming_share_id(todo_id: str) -> str:
    """Return the live share_id for a shared todo token, matching share or global id."""
    token = (todo_id or "").strip()
    if not token:
        return ""
    try:
        rows = api_request("GET", "/api/todo/shared").json()
    except (httpx.HTTPError, ValueError, TypeError):
        return ""
    if not isinstance(rows, list):
        return ""
    for row in rows:
        if not isinstance(row, dict):
            continue
        if (row.get("share_id") or "").strip() == token or (row.get("global_id") or "").strip() == token:
            return (row.get("share_id") or "").strip()
    return ""


_SIZE_UNITS = ("B", "KB", "MB", "GB", "TB")


def _size_label(size_bytes):
    """Human-readable size for an associated path: `48 KB`, `1.2 MB`."""
    if size_bytes is None:
        return None
    value = float(size_bytes)
    unit = 0
    # Promote at 1024 and also when one decimal would round up to 1024.
    while unit < len(_SIZE_UNITS) - 1 and (value >= 1024 or f"{value:.1f}" == "1024.0"):
        value /= 1024
        unit += 1
    text = f"{value:.1f}".rstrip("0").rstrip(".")
    return f"{text} {_SIZE_UNITS[unit]}"


def _file_kind(content_key):
    """Type label from the path suffix: `png`, or `file` when there is none."""
    name = (content_key or "").rstrip("/").rsplit("/", 1)[-1]
    if "." not in name[1:]:
        return "file"
    return name.rsplit(".", 1)[-1].lower() or "file"


def _asset_suffix(note):
    """Locator suffix for an associated non-Markdown path, empty for `.md` rows.

    Payloads without file metadata (an older API) and Markdown rows keep their
    line unchanged; a row whose stat failed shows `(unavailable)`.
    """
    content_key = note.get("content_key") or ""
    if content_key.lower().endswith(".md"):
        return ""
    if not any(key in note for key in ("kind", "exists", "unavailable")):
        return ""
    if note.get("unavailable") or note.get("exists") is None:
        return "  (unavailable)"
    if note.get("exists") is False:
        return "  (missing)"
    size = _size_label(note.get("size_bytes"))
    mtime = note.get("mtime")
    when = ms_to_local(mtime) if mtime is not None else None
    if note.get("kind") == "dir":
        parts = ("dir", f"{note.get('file_count') or 0} files", size, when)
    elif note.get("kind") == "file":
        parts = (_file_kind(content_key), size, when)
    else:
        return ""
    return "  (" + " · ".join(part for part in parts if part) + ")"


def render_todo(todo: dict) -> str:
    """Render one todo detail payload as plain text."""
    lines = []
    echo = lines.append

    echo(f"ID:        {todo['todo_id']}")
    if todo.get('global_id'):
        echo(f"Global:    {todo['global_id']}")
    echo(f"Name:      {todo['name']}")
    echo(f"Status:    {todo['status']}")
    wait = todo.get('machine_wait')
    if todo['status'] == 'active' and wait:
        until = utc_to_local(datetime.fromtimestamp(wait['until'] / 1000, tz=timezone.utc).isoformat())
        echo(f"Waiting:   {wait['on']} until {until} (chat {wait['chat_id']})")
    echo(f"Priority:  {todo.get('priority') or '-'}")
    effective = todo.get('effective_language')
    if effective:
        source = "this todo" if todo.get('language_source') == 'todo' else "account preference"
        echo(f"Language:  {effective} ({source})")
    echo(f"Due:       {todo.get('due_date') or '-'}")
    echo(f"Pinned:    {bool(todo.get('pinned'))}")
    echo(f"SLA:       {sla_label(todo)}")
    label = wakeup_label(todo)
    if label:
        echo(f"Wakeup:    {label}")
    release = release_slot_label(todo)
    if release:
        echo(f"Release:   {release}")
    runtime = runtime_label(todo)
    if runtime:
        echo(f"Runtime:   {runtime}")
    echo(f"Tags:      {', '.join(todo['tags']) if todo.get('tags') else '-'}")
    if todo.get('handle_chat'):
        echo(f"Handle:    {todo['handle_chat']}")
    if todo.get('desc'):
        echo(f"Desc:      {todo['desc']}")
    if todo.get('progress'):
        echo(f"Progress:  {todo['progress']}")
    if todo.get('leader_claim'):
        echo(leader_line(todo['leader_claim']))
    if todo.get('completed_at'):
        echo(f"Completed: {todo['completed_at']}")
    if todo.get('created_at'):
        echo(f"Created:   {todo['created_at']}")
    if todo.get('notes'):
        echo("Notes:")
        for n in todo['notes']:
            tags = ""
            if n.get("front_matter") and n["front_matter"].get("tags"):
                tags = f" [{', '.join(n['front_matter']['tags'])}]"
            echo(f"  {n['note_id']}{tags}: {n['content_key']}{_asset_suffix(n)}")
    if todo.get('links'):
        echo("Links:")
        for link in todo['links']:
            tags = ""
            if link.get("tags"):
                tags = f" [{', '.join(link['tags'])}]"
            label = link.get('title') or link.get('base_url') or "-"
            echo(f"  {link['activity_id']}{tags}: {label} ({link['link_id']})")
    return "\n".join(lines)


@click.command('get')
@click.argument('todo_id')
@click.option('--trace-context', is_flag=True,
              help='Append trace chats, worktrees, deliveries and releases summary')
def todo_get(todo_id, trace_context):
    """Show todo details. Accepts the per-user todo ID or its global ID."""
    try:
        resp = api_request("GET", "/api/todo/detail", params={"todo_id": todo_id})
    except httpx.HTTPStatusError as exc:
        if exc.response is not None and exc.response.status_code == 404:
            share_id = _incoming_share_id(todo_id)
            if share_id:
                raise click.ClickException(
                    f"not your todo; open it with `y todo shared open {share_id}`"
                ) from exc
        raise
    todo = resp.json()
    output = render_todo(todo)
    if trace_context:
        output += "\n" + trace_context_text(todo['todo_id'])
    click.echo(output)
