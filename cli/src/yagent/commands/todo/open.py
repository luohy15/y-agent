import os

import click
import httpx

from yagent.api_client import _http_error_detail, api_request
from yagent.commands.todo.context import trace_context_text
from yagent.commands.todo.get import render_todo


@click.command("open")
@click.argument("todo_id")
@click.option("--chat-id", "chat_id", default=None,
              help="Coordinator chat id (default: $Y_CHAT_ID)")
def todo_open(todo_id, chat_id):
    """Claim, activate and print a todo with its trace context."""
    chat_id = chat_id or os.environ.get("Y_CHAT_ID")
    if not chat_id:
        raise click.UsageError("pass --chat-id or set Y_CHAT_ID")
    try:
        resp = api_request(
            "POST", "/api/todo/open",
            json={"todo_id": todo_id, "chat_id": chat_id},
        )
    except httpx.HTTPStatusError as exc:
        click.echo(f"Error: {_http_error_detail(exc.response)}", err=True)
        raise SystemExit(1) from exc
    todo = resp.json()
    info = todo.get("open") or {}
    claim = todo.get("leader_claim") or {}
    if info.get("activated"):
        state = f"activated from {info.get('status_before')}"
    else:
        state = f"status {todo.get('status')} unchanged"
    click.echo(
        f"Open:      {info.get('claim', '-')} by {claim.get('chat_id')} ({state})"
    )
    click.echo(render_todo(todo))
    click.echo(trace_context_text(todo["todo_id"]))
