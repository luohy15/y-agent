import sys
import time
from datetime import datetime

import click
import httpx

from yagent.api_client import api_request
from yagent.time_util import _get_configured_tz

WAIT_TIMEOUT_SECONDS = 300
WAIT_POLL_SECONDS = 5


@click.group('digest')
def link_digest_group():
    """Daily RSS digest."""
    pass


@link_digest_group.command('list')
def link_digest_list():
    """List dates that have a generated daily digest."""
    days = api_request("GET", "/api/link/digest/days").json().get("days") or []
    if not days:
        click.echo("No digests found")
        return
    for day in days:
        click.echo(day)


def _fetch_digest(date_value):
    params = {"date": date_value} if date_value else None
    try:
        resp = api_request("GET", "/api/link/digest", params=params)
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            return None
        raise
    payload = resp.json()
    if not payload.get("markdown"):
        return None
    return payload


@link_digest_group.command('get')
@click.argument('date', required=False)
def link_digest_get(date):
    """Print a daily digest (default: the latest)."""
    payload = _fetch_digest(date)
    if payload is None:
        if date:
            click.echo(f"Digest not found: {date}", err=True)
            sys.exit(1)
        click.echo("No digest available")
        return
    click.echo(payload["markdown"])


@link_digest_group.command('generate')
@click.option('--date', 'date_value', default=None, help='Report date (YYYY-MM-DD, default: today).')
@click.option('--notify', is_flag=True, help='Also push a short notification to the gateway.')
@click.option('--wait', is_flag=True, help='Wait for the digest to appear, then print it.')
def link_digest_generate(date_value, notify, wait):
    """Queue a daily digest generation."""
    payload = {"notify": bool(notify)}
    if date_value:
        payload["date"] = date_value
    try:
        api_request("POST", "/api/link/digest/generate", json=payload)
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 422:
            click.echo(f"Invalid date: {date_value}", err=True)
            sys.exit(1)
        raise
    target_date = date_value or datetime.now(_get_configured_tz()).date().isoformat()
    if not wait:
        click.echo(f"Digest generation queued for {target_date}")
        return
    deadline = time.monotonic() + WAIT_TIMEOUT_SECONDS
    while True:
        digest = _fetch_digest(target_date)
        if digest:
            click.echo(digest["markdown"])
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            click.echo(f"Timed out waiting for digest {target_date}", err=True)
            sys.exit(1)
        time.sleep(min(WAIT_POLL_SECONDS, remaining))
