"""`y usage users` (todo 5126): per-user usage summary for an admin caller."""

from __future__ import annotations

import json
from datetime import timedelta

import click

from storage.service import model_usage_window as usage_service
from storage.service.time_range import parse_time_range
from storage.service.user import get_cli_user_id
from storage.util import local_today


def _window(time_expr: str | None, from_date: str | None,
            to_date: str | None) -> tuple[str | None, str | None]:
    if time_expr:
        try:
            start, end = parse_time_range(time_expr)
        except ValueError as exc:
            raise click.ClickException(f"invalid time range: {exc}") from exc
        from_date = start.isoformat() if start else None
        to_date = (end - timedelta(days=1)).isoformat() if end else None
    else:
        today = local_today().isoformat()
        from_date = from_date or today
        to_date = to_date or today
    return from_date, to_date


@click.command("users")
@click.option("--time", "time_expr", default=None, help="Shared time grammar (today, ytd, a range)")
@click.option("--from", "from_date", default=None, help="Inclusive start date, YYYY-MM-DD")
@click.option("--to", "to_date", default=None, help="Inclusive end date, YYYY-MM-DD")
@click.option("--json", "as_json", is_flag=True, help="Print the raw response")
def users(time_expr, from_date, to_date, as_json):
    """Show each user's tokens, requests and paid cost (admin only)."""
    from_date, to_date = _window(time_expr, from_date, to_date)
    try:
        rows = usage_service.users_summary(
            get_cli_user_id(), from_date=from_date, to_date=to_date)
    except PermissionError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        click.echo(json.dumps(rows, indent=2))
        return
    for row in rows:
        basis = row.get("cost_basis") or "unknown"
        if basis == "unknown":
            cost = "-"
        elif basis == "estimated":
            cost = f"~${row['cost']:.4f}"
        else:
            cost = f"${row['cost']:.4f}"
        click.echo(
            f"{row['user_id']}  {row['all_tokens']} tokens  {row['requests']} requests  "
            f"{cost} ({basis})  {row.get('email') or '-'}"
        )
