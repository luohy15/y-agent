import click
import httpx

from yagent.api_client import api_request
from yagent.commands.gateway.click import resolve_source_ids


def _post(path, body):
    try:
        return api_request("POST", path, json=body)
    except httpx.HTTPStatusError as exc:
        click.echo(str(exc), err=True)
        raise SystemExit(1) from exc


@click.command("closeout")
@click.argument("todo_id")
@click.option("--note", "notice", required=True, help="Awaiting note (one sentence, max 200 characters)")
@click.option("-m", "--message", "message", required=True, help="One-line gateway notification")
@click.option("--chat-id", "chat_id", default=None, help="Coordinator chat id (default: $Y_CHAT_ID)")
def todo_closeout(todo_id, notice, message, chat_id):
    """Close a trace for user action: awaiting note, gateway notice, then release."""
    if not " ".join(notice.split()):
        raise click.UsageError("--note must be a non-empty sentence")
    if not message.strip():
        raise click.UsageError("Provide a non-empty --message")
    source_todo, source_chat = resolve_source_ids(todo_id, chat_id, None)
    if not source_chat:
        raise click.UsageError("pass --chat-id or set Y_CHAT_ID")

    todo = _post(
        "/api/todo/status",
        {"todo_id": source_todo, "status": "awaiting", "notice": notice},
    ).json()
    click.echo(f"Todo '{todo['name']}' ({todo['todo_id']}): {todo['status']}")

    payload = _post(
        "/api/gateway/send",
        {"text": message, "todo_id": source_todo, "chat_id": source_chat},
    ).json()
    if payload.get("ok") is False:
        click.echo(f"gateway send failed: {payload.get('error') or 'unknown error'}", err=True)
        raise SystemExit(1)
    if payload.get("status") == "deferred":
        reason = payload.get("deferred") or "window"
        click.echo(f"deferred via {payload.get('channel')} ({reason})")
    else:
        click.echo(f"sent via {payload.get('channel')}")

    released = _post(
        "/api/todo/release",
        {"todo_id": source_todo, "chat_id": source_chat},
    ).json()
    click.echo(f"Leader: {released.get('status')}")
