import json

import click

from storage.service import model_pricing as pricing_service
from storage.service import model_usage_backend as ledger_service
from storage.service.user import get_cli_user_id


@click.command("backfill")
@click.option("--days", type=int, default=32, help="Local days to roll up (default 32)")
@click.option("--user-id", type=int, default=None, help="Internal user id (default: CLI user)")
@click.option("--json", "as_json", is_flag=True, help="Emit the raw result envelope")
def backfill(days: int, user_id: int | None, as_json: bool):
    """One-shot historical ledger rollup into both usage window grains.

    Rewrites this user's last `days` local days from the request ledger
    (`model_request_usage`): every source, including `openrouter`, is per-user
    ledger rollup (todo 5126). This is manual; the recurring worker only spans
    yesterday + today.
    """
    target_user_id = user_id or get_cli_user_id()
    flat_subscriptions = pricing_service.load_overrides(target_user_id)["flat_subscriptions"]
    result = ledger_service.sync_backend(
        target_user_id, days=days, flat_subscriptions=flat_subscriptions)
    if as_json:
        click.echo(json.dumps(result, indent=2))
        return
    click.echo(f"ledger: {result.get('status')} ({result.get('rows', 0)} rows)")
