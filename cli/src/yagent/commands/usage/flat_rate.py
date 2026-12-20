"""`y usage flat-rate list`: recorded monthly subscription usage snapshots.

Reads the `model_flat_usage` snapshots written by `y usage sync` (todos 4891,
4918). Each snapshot pins the month's fee (when configured), token totals, and
effective USD/token price, so a later fee change or ledger expiry cannot
rewrite history. Subscription usage is token-only in the usage windows; these
snapshots are the separate subscription cost record.
"""

import json

import click

from storage.service import model_flat_usage as flat_service
from storage.service.user import get_cli_user_id


def _price(value, scale: float) -> str:
    if value is None:
        return "-"
    return f"{value * scale:.12f}" if scale == 1 else f"{value * scale:.6f}"


def _fee(value) -> str:
    if value is None:
        return "-"
    return f"{value:.2f}"


@click.group("flat-rate")
def flat_rate_group():
    """Flat subscription monthly usage records and effective unit prices."""


@flat_rate_group.command("list")
@click.option("--source", default=None, help="Limit to one subscription source")
@click.option("--month", default=None, help="Calendar month YYYY-MM (default: current month)")
@click.option("--json", "as_json", is_flag=True, help="Output the records as JSON")
def flat_rate_list(source: str | None, month: str | None, as_json: bool):
    """List monthly subscription snapshots and their effective unit price."""
    try:
        records = flat_service.list_records(
            get_cli_user_id(), source=source, month=month,
        )
    except ValueError as exc:
        raise click.BadParameter(str(exc), param_hint="--month") from exc
    if as_json:
        click.echo(json.dumps(records, indent=2, ensure_ascii=False))
        return
    if not records:
        click.echo("no flat subscription usage recorded")
        return
    click.echo(
        f"{'source':<12} {'month':<8} {'fee_usd':>10} {'total_tokens':>16} "
        f"{'usd_per_1m':>12} {'usd_per_token':>18} {'finalized':<9} updated_at"
    )
    for record in records:
        unit = record["unit_price_usd_per_token"]
        click.echo(
            f"{record['source']:<12} {record['month']:<8} "
            f"{_fee(record['monthly_fee_usd']):>10} {record['total_tokens']:>16} "
            f"{_price(unit, 1_000_000):>12} {_price(unit, 1):>18} "
            f"{str(record['finalized']).lower():<9} {record['updated_at'] or '-'}"
        )
