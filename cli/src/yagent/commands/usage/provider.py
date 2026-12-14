"""`y usage provider` (todo 4758): read-time provider cache performance.

Reads the request ledger's observed upstream provider, folds it per local hour
(one row per provider) and, with `--review`, adds the exclusion counterfactual
the routing decision needs. `--analytics --day <d>` reconciles one day against
the OpenRouter Analytics provider dimension; that pull is read-only and writes
no usage window.
"""

from __future__ import annotations

import json
from datetime import date

import click
from click.core import ParameterSource

from storage.service import model_usage_provider as provider_service
from storage.service.user import get_cli_user_id


def _day_option(ctx, param, value):
    if value is None:
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise click.BadParameter("expected YYYY-MM-DD") from exc


def _pct(value) -> str:
    return f"{value * 100:.1f}%" if isinstance(value, (int, float)) else "-"


def _print_hourly(payload: dict) -> None:
    coverage = payload["coverage"]
    click.echo(f"window {payload['window']}")
    if coverage.get("requests"):
        click.echo(
            f"coverage: ledger={coverage['requests']} req  "
            f"dsh annotated={coverage['dsh_annotated']}/{coverage['dsh_requests']} "
            f"({_pct(coverage['dsh_coverage'])})"
        )
    for row in payload["rows"]:
        click.echo(
            f"{row['usage_date']} {row['usage_hour']:02d}h  {row['provider']:<14} "
            f"req={row['requests']:>6}  share={_pct(row['cache_share']):>6}  "
            f"prompt={row['prompt_tokens']}"
        )
    if not payload["rows"]:
        click.echo("no provider observation in this window")
    totals = payload.get("totals") or {}
    click.echo(
        f"total  req={totals.get('requests', 0)}  share={_pct(totals.get('cache_share'))}  "
        f"prompt={totals.get('prompt_tokens', 0)}"
    )


def _print_chat(payload: dict) -> None:
    coverage = payload["coverage"]
    click.echo(f"chat {payload['chat_id']}")
    click.echo(
        f"dsh rows annotated={coverage['dsh_annotated']}/{coverage['dsh_requests']} "
        f"({_pct(coverage['dsh_coverage'])})  ledger={coverage['requests']} req"
    )
    for row in payload["rows"]:
        click.echo(
            f"  {row['provider']:<14} req={row['requests']:>6}  "
            f"share={_pct(row['cache_share']):>6}  prompt={row['prompt_tokens']}"
        )
    if not payload["rows"]:
        click.echo("  no provider observation for this chat")


def _print_review(payload: dict) -> None:
    coverage = payload["coverage"]
    overall = payload["overall"]
    click.echo(
        f"window {payload['window']}  annotated req={overall['requests']}  "
        f"share={_pct(overall['cache_share'])}  "
        f"dsh coverage={_pct(coverage['dsh_coverage'])}"
    )
    click.echo(f"  {'provider':<14} {'req':>6}  {'share':>6}  {'without':>7}  {'gain':>7}")
    for row in payload["providers"]:
        gain = None
        if isinstance(row["without_share"], (int, float)) and isinstance(
                overall["cache_share"], (int, float)):
            gain = (row["without_share"] - overall["cache_share"]) * 100
        gain_str = f"{gain:+.2f}pp" if gain is not None else "-"
        click.echo(
            f"  {row['provider']:<14} {row['requests']:>6}  "
            f"{_pct(row['cache_share']):>6}  {_pct(row['without_share']):>7}  {gain_str:>7}"
        )
    recommended = payload["recommended"]
    exclude = ", ".join(
        f"{row['provider']} ({row['gain_pp']:+.2f}pp)" for row in recommended["exclude"]
    ) or "none"
    click.echo(
        f"recommended exclude (floor {recommended['floor']}, "
        f"min {recommended['min_requests']} req): {exclude}"
    )
    click.echo(f"kept: {', '.join(recommended['kept']) or 'none'}")


def _print_analytics(payload: dict, ledger_rows: list[dict]) -> None:
    window = payload.get("window")
    label = window.get("label") if isinstance(window, dict) else (window or "-")
    click.echo(
        f"analytics provider dimension {label}  "
        f"status={payload.get('status')}"
        + (f"  reason={payload['reason']}" if payload.get("reason") else "")
    )
    if payload.get("status") != "ok":
        return
    ledger = {row["provider"]: row for row in ledger_rows}
    click.echo(
        f"  {'provider':<14} {'req':>6}  {'share':>6}  "
        f"{'ledger req':>10}  {'ledger share':>12}  {'Δreq':>7}"
    )
    for row in payload["rows"]:
        side = ledger.get(provider_service.canonical_provider(row["provider"]) or "")
        ledger_req = side["requests"] if side else 0
        ledger_share = side["cache_share"] if side else None
        delta = (
            f"{(ledger_req - row['requests']) / row['requests'] * 100:+.1f}%"
            if row["requests"] else "-"
        )
        click.echo(
            f"  {row['provider']:<14} {row['requests']:>6}  {_pct(row['cache_share']):>6}  "
            f"{ledger_req:>10}  {_pct(ledger_share):>12}  {delta:>7}"
        )
    totals = payload["totals"]
    click.echo(
        f"  total          {totals['requests']:>6}  {_pct(totals['cache_share']):>6}  "
        f"{sum(row['requests'] for row in ledger_rows):>10}"
    )


@click.command("provider")
@click.option("--days", type=click.IntRange(min=1), default=1, show_default=True,
              help="Last N local days including today")
@click.option("--day", default=None, callback=_day_option, help="One local day, YYYY-MM-DD")
@click.option("--chat", "chat_id", default=None, help="Show one chat's provider mix")
@click.option("--review", "do_review", is_flag=True,
              help="Add the exclusion counterfactual and recommendation")
@click.option("--analytics", "do_analytics", is_flag=True,
              help="Reconcile --day against the OpenRouter Analytics provider dimension")
@click.option("--json", "as_json", is_flag=True, help="Print the raw JSON envelope")
@click.pass_context
def provider(ctx, days: int, day: str | None, chat_id: str | None, do_review: bool,
             do_analytics: bool, as_json: bool):
    """Show request-level upstream providers and their cache share."""
    if day is not None and ctx.get_parameter_source("days") is ParameterSource.COMMANDLINE:
        raise click.UsageError("--days and --day are mutually exclusive")
    if do_analytics and (not day or chat_id):
        raise click.BadParameter("--analytics requires --day and no --chat")
    user_id = get_cli_user_id()
    if chat_id:
        payload = provider_service.provider_for_chat(user_id, chat_id)
        if as_json:
            click.echo(json.dumps(payload))
            return
        _print_chat(payload)
        return
    payload = (provider_service.review(user_id, days=days, day=day) if do_review
               else provider_service.provider_rows(user_id, days=days, day=day))
    analytics_ledger = None
    if do_analytics:
        payload["analytics"] = provider_service.analytics_day(day)
        analytics_ledger = payload["providers"] if do_review else provider_service.provider_totals(
            user_id, days=days, day=day)["providers"]
    if as_json:
        click.echo(json.dumps(payload))
        return
    if do_review:
        _print_review(payload)
    else:
        _print_hourly(payload)
    if do_analytics:
        _print_analytics(payload["analytics"], analytics_ledger)
