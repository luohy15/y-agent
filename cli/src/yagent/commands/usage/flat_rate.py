"""`y usage flat-rate list`: window-derived monthly subscription usage.

Reads the current local month's day windows for subscription providers (todos
4891, 4918, 5146). The configured monthly fee comes from the owner's
`model_pricing.flat_subscriptions`; the effective USD/token price is computed
from the month's window tokens.
"""

import json

import click

from storage.service import subscription_usage as subscription_service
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
    """Subscription monthly usage records and effective unit prices."""


@flat_rate_group.command("list")
@click.option("--provider", default=None, help="Limit to one subscription provider")
@click.option("--month", default=None, help="Calendar month YYYY-MM (default: current month)")
@click.option("--json", "as_json", is_flag=True, help="Output the records as JSON")
def flat_rate_list(provider: str | None, month: str | None, as_json: bool):
    """List monthly subscription usage and its effective unit price."""
    try:
        records = subscription_service.list_records(
            get_cli_user_id(), provider=provider, month=month,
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
        f"{'provider':<12} {'month':<8} {'started_at':<12} {'fee_usd':>10} "
        f"{'total_tokens':>16} {'usd_per_1m':>12} {'usd_per_token':>18} updated_at"
    )
    for record in records:
        unit = record["unit_price_usd_per_token"]
        click.echo(
            f"{record['provider']:<12} {record['month']:<8} "
            f"{record['started_at'] or '-':<12} "
            f"{_fee(record['monthly_fee_usd']):>10} {record['total_tokens']:>16} "
            f"{_price(unit, 1_000_000):>12} {_price(unit, 1):>18} "
            f"{record['updated_at'] or '-'}"
        )
