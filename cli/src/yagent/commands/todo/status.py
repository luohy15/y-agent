import click
from yagent.api_client import api_request

_STATUSES = ("pending", "active", "awaiting", "completed", "deleted")


@click.command("status")
@click.argument("todo_id")
@click.argument("status", type=click.Choice(_STATUSES, case_sensitive=True))
@click.option("--chat", "chat_id", default=None, help="Retired; accepted for old callers and ignored")
@click.option("--note", "notice", default=None, help="One-sentence context for the attention DM (awaiting only)")
def todo_status(todo_id, status, chat_id, notice):
    """Set a todo's status. --chat is retired and ignored; --note is awaiting-only."""
    if chat_id is not None and status != "awaiting":
        raise click.UsageError("--chat is only valid when status is awaiting")
    if notice is not None and status != "awaiting":
        raise click.UsageError("--note is only valid when status is awaiting")
    if notice is not None and not " ".join(notice.split()):
        raise click.UsageError("--note must be a non-empty sentence")
    if chat_id is not None:
        click.echo("warning: --chat is retired and ignored; the entry chat is derived", err=True)
    body = {"todo_id": todo_id, "status": status}
    if notice is not None:
        body["notice"] = notice
    resp = api_request("POST", "/api/todo/status", json=body)
    todo = resp.json()
    click.echo(f"Todo '{todo['name']}' ({todo['todo_id']}): {todo['status']}")
    if status == "awaiting" and notice is None:
        click.echo("No --note supplied; the attention DM will have no context line.")
