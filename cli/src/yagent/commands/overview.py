"""`y overview`: one-screen read-only global trace overview (todo 4699)."""

import json
import time

import click
import httpx

from storage.service.overview import VALID_STATUSES, parse_window
from storage.service.todo_history import summarize
from yagent.api_client import api_request

_SECTION_MORE = "  more: raise --limit to see the rest"
_EMPTY = "  -"


def _span(ms):
    if not ms:
        return "?"
    for unit, factor in (("d", 86_400_000), ("h", 3_600_000), ("m", 60_000)):
        if ms % factor == 0:
            return f"{ms // factor}{unit}"
    return f"{ms}ms"


def _ago(unix_ms, now_ms):
    if not unix_ms:
        return "-"
    delta = max(0, int(now_ms) - int(unix_ms))
    if delta < 60_000:
        return "now"
    minutes = delta // 60_000
    if minutes < 60:
        return f"{minutes}m"
    hours = minutes // 60
    if hours < 48:
        return f"{hours}h"
    return f"{hours // 24}d"


def _chat(record):
    return record.get("leader_chat") or record.get("handle_chat") or "-"


def _trace_lines(record, now_ms, show_progress=True):
    name = summarize(record.get("name"), 48)
    status = record.get("status") or "-"
    if show_progress:
        progress_age = _ago(record.get("progress_unix"), now_ms)
        activity_age = _ago(record.get("last_activity_unix"), now_ms)
        when = (progress_age if progress_age == activity_age or activity_age == "-"
                else f"{progress_age}/{activity_age}")
    else:
        when = _ago(record.get("last_activity_unix"), now_ms)
    line = f"  {record.get('todo_id', '?')}  {status:<7}  {when:>7}  {_chat(record)}  {name}"
    progress = summarize(record.get("progress_summary"), 72)
    if show_progress and progress:
        line += f"  | {progress}"
    return [line]


def _awaiting_lines(record, now_ms):
    name = summarize(record.get("name"), 48)
    line = (f"  {record.get('todo_id', '?')}  "
            f"{_ago(record.get('waiting_since_unix'), now_ms):>4}  "
            f"{record.get('handle_chat') or '-'}  {name}")
    lines = [line]
    note = summarize(record.get("note_summary"), 96)
    if note:
        lines.append(f"      note: {note}")
    return lines


def _chat_lines(record, now_ms):
    return [
        f"  {record.get('chat_id', '?')}  trace {record.get('trace_id') or '-'}  "
        f"{record.get('status') or '-':<7}  {_ago(record.get('updated_at_unix'), now_ms)}"
    ]


def _section(lines, title, count, rows, renderer, now_ms, more):
    lines.append("")
    lines.append(f"{title} ({count})")
    if not rows:
        lines.append(_EMPTY)
    for record in rows:
        lines.extend(renderer(record, now_ms))
    if more:
        lines.append(_SECTION_MORE)


def render_overview(data, now_ms=None):
    """Render the overview payload as plain lines for one-screen terminal output."""
    now_ms = now_ms if now_ms is not None else data.get("generated_at_unix") or int(time.time() * 1000)
    header = "overview"
    if data.get("since_ms"):
        header += f"  since {_span(data['since_ms'])}"
    if data.get("stale_ms"):
        header += f"  stale {_span(data['stale_ms'])}"
    if data.get("limit"):
        header += f"  limit {data['limit']}"
    lines = [header]

    more = data.get("has_more") or {}
    traces = data.get("traces") or []
    awaiting = data.get("awaiting") or []
    chats = data.get("chats") or []
    stuck = data.get("stuck") or []

    _section(lines, "active traces", len(traces), traces, _trace_lines, now_ms,
             bool(more.get("traces")))
    _section(lines, "awaiting", len(awaiting), awaiting, _awaiting_lines, now_ms,
             bool(more.get("awaiting")))
    _section(lines, "recent chats", len(chats), chats, _chat_lines, now_ms,
             bool(more.get("chats")))
    _section(lines, "suspect stuck", len(stuck), stuck,
             lambda record, now: _trace_lines(record, now, show_progress=False),
             now_ms, bool(more.get("stuck")))
    lines.append("")
    lines.append("summary only: use `y todo get <id>` / `y chat get <id>` for detail")
    return lines


@click.command("overview")
@click.option("--since", default="24h", show_default=True,
              help="Window for active traces and recent chats, e.g. 90m, 24h, 3d")
@click.option("--limit", type=click.IntRange(1, 30), default=6, show_default=True,
              help="Max rows per section")
@click.option("--status", default="active", show_default=True,
              help="Active-trace status filter: pending, active, awaiting (comma-separated)")
@click.option("--stale", default="6h", show_default=True,
              help="Silence before an active trace counts as suspect stuck")
@click.option("--json", "as_json", is_flag=True, help="Output the raw JSON envelope")
def overview(since, limit, status, stale, as_json):
    """Show a one-screen read-only overview of recent traces and chats."""
    if parse_window(since) is None:
        raise click.UsageError("--since must be <N>{m,h,d} with N > 0")
    if parse_window(stale) is None:
        raise click.UsageError("--stale must be <N>{m,h,d} with N > 0")
    statuses = [value.strip() for value in status.split(",") if value.strip()]
    if not statuses or any(value not in VALID_STATUSES for value in statuses):
        raise click.UsageError("--status must be one of pending, active, awaiting")
    try:
        data = api_request(
            "GET", "/api/overview",
            params={"since": since, "limit": limit, "status": status, "stale": stale},
        ).json()
    except httpx.HTTPStatusError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        click.echo(json.dumps(data, ensure_ascii=False))
        return
    for line in render_overview(data, now_ms=data.get("generated_at_unix")):
        click.echo(line)
