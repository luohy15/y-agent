import os

import click
import httpx

from yagent.api_client import api_request, _http_error_detail


@click.command("handoff")
@click.option("--to", "identity", required=True, help="Target module Manager identity (module slug).")
@click.option("--message", "-m", required=True, help="Context summary plus the original request.")
@click.option("--chat-id", "-c", "from_chat_id", default=None, help="Source general Manager chat id (defaults to $Y_CHAT_ID).")
def chat_handoff(identity: str, message: str, from_chat_id: str | None):
    """Hand a module request from the web general Manager to a module Manager.

    One-way: the target continues the conversation with the supplied summary
    and never calls back. No todo/trace is created.
    """
    from_chat_id = from_chat_id or os.environ.get("Y_CHAT_ID")
    if not from_chat_id:
        click.echo("Error: source chat id is required (pass --chat-id or set Y_CHAT_ID).", err=True)
        raise SystemExit(2)
    try:
        resp = api_request("POST", "/api/chat/handoff", json={
            "identity": identity,
            "message": message,
            "from_chat_id": from_chat_id,
        })
        data = resp.json()
    except httpx.HTTPStatusError as e:
        click.echo(f"Error: {_http_error_detail(e.response)}", err=True)
        raise SystemExit(1) from e
    click.echo(data.get("to_chat_id", ""))
