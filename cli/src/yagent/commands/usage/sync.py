import json

import click

from storage.service import model_usage_window as usage_service
from storage.service.user import get_cli_user_id


@click.command("sync")
@click.option(
    "--source",
    type=click.Choice([
        "openrouter", "deepseek", "agy", "inline", "relay",
        "baseten", "fireworks", "opencode", "aiping", "unknown",
    ]),
    default=None,
    help="Limit to one source (default: all)",
)
@click.option("--user-id", type=int, default=None, help="Internal user id (default: CLI user)")
@click.option("--json", "as_json", is_flag=True, help="Emit the raw result envelope")
def sync(source: str | None, user_id: int | None, as_json: bool):
    """Roll the per-user request ledger up into daily + hourly usage windows.

    With no `--source`, every source (openrouter, deepseek, agy, inline, a
    legacy relay pipe, and each configured flat subscription such as opencode)
    is a ledger rollup for this user. OpenRouter Analytics is read-only and
    never writes an account-wide aggregate into a user's window (todo 5126).
    """
    target_user_id = user_id or get_cli_user_id()
    result = usage_service.sync(target_user_id, source=source)
    if as_json:
        click.echo(json.dumps(result, indent=2))
        return
    results = result.get("results") or []
    for r in results:
        line = f"{r.get('source', '?')}: {r.get('status')} ({r.get('rows', 0)} rows)"
        reason = r.get("reason")
        if reason:
            line += f" - {reason}"
        sources = r.get("sources")
        if sources:
            line += f" sources={','.join(sources)}"
        click.echo(line)
    reason = result.get("reason")
    if reason:
        click.echo(f"{result.get('status', 'unknown')}: {reason}")
    elif not results:
        click.echo(f"{result.get('status', 'unknown')}: no sources")
