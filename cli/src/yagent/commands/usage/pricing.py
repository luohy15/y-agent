"""`y usage pricing show|set|clear`: owner model alias and provider-price overrides.

The payload lives in the existing `user_preference` row keyed `model_pricing`;
the host reads it on every usage write/sync. Validation is shared with the
runtime service so a malformed payload is refused before it is stored.
"""

import json

import click

from storage.service import model_pricing
from yagent.api_client import api_request


PRICING_KEY = model_pricing.PRICING_PREFERENCE_KEY


@click.group("pricing")
def pricing_group():
    """Manage model alias and provider-price overrides (`model_pricing`)."""


@pricing_group.command("show")
def pricing_show():
    """Print the stored `model_pricing` payload."""
    payload = api_request(
        "GET", "/api/user-preference", params={"key": PRICING_KEY}
    ).json()
    value = payload.get("value")
    if value is None:
        click.echo("model_pricing is not set")
        return
    try:
        value = model_pricing.validate_overrides(value)
    except ValueError as exc:
        raise click.ClickException(f"stored model_pricing is invalid: {exc}") from exc
    click.echo(json.dumps(value, indent=2, ensure_ascii=False))


@pricing_group.command("set")
@click.option(
    "--file",
    "file_path",
    type=click.Path(exists=True, dir_okay=False, readable=True),
    required=True,
    help="JSON file with the model_pricing payload",
)
def pricing_set(file_path):
    """Validate and store a `model_pricing` payload."""
    try:
        with open(file_path, encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise click.ClickException(f"invalid model_pricing JSON file: {exc}") from exc
    try:
        value = model_pricing.validate_overrides(raw)
    except ValueError as exc:
        raise click.ClickException(f"invalid model_pricing: {exc}") from exc
    api_request(
        "PUT", "/api/user-preference",
        json={"key": PRICING_KEY, "value": value},
    )
    click.echo(json.dumps(value, indent=2, ensure_ascii=False))


@pricing_group.command("clear")
def pricing_clear():
    """Delete the stored `model_pricing` payload."""
    api_request("DELETE", "/api/user-preference", params={"key": PRICING_KEY})
    click.echo("model_pricing cleared")
