import json

import click

from storage.service import model_pricing as pricing_service
from storage.service import model_usage_analytics as analytics_service
from storage.service import model_usage_backend as ledger_service
from storage.service.user import get_cli_user_id


@click.command("backfill")
@click.option("--days", type=int, default=32, help="Local days to pull (default 32)")
@click.option("--user-id", type=int, default=None, help="Internal user id (default: CLI user)")
@click.option("--json", "as_json", is_flag=True, help="Emit the raw result envelope")
def backfill(days: int, user_id: int | None, as_json: bool):
    """One-shot historical backfill of OpenRouter Analytics into both grains.

    Pulls the provider's hourly buckets for the last `days` local days and
    re-buckets them into local hour and local day rows. It also runs the
    ledger rollup so non-analytics sources are current. This is manual; the
    recurring worker only spans yesterday + today.
    """
    target_user_id = user_id or get_cli_user_id()
    provider_aliases = pricing_service.load_overrides(target_user_id)["aliases"]
    result = analytics_service.sync_analytics(
        target_user_id, days=days, provider_aliases=provider_aliases)
    result["ledger"] = ledger_service.sync_backend(target_user_id)
    if as_json:
        click.echo(json.dumps(result, indent=2))
        return
    click.echo(f"openrouter: {result.get('status')} ({result.get('rows', 0)} rows)")
    click.echo(f"  ledger: {result['ledger'].get('status')}")
