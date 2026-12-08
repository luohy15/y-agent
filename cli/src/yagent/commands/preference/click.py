import os

import click

from storage.service.user_preference import (
    DEFAULT_LANGUAGE,
    LANGUAGE_KEY,
    LANGUAGES,
    normalize_language,
)

from yagent.api_client import api_request

# `zh` is the legacy alias written by the first release; it stays accepted on
# write but is not advertised in the help metavar and is stored as `zhs`.
_VALUE_CHOICES = click.Choice([*LANGUAGES, "zh", "default"])


@click.group("preference")
def preference_group():
    """Read or set your personal preferences."""


@preference_group.command("get")
@click.argument("key", type=click.Choice([LANGUAGE_KEY]), metavar="language")
def preference_get(key):
    """Print the effective value of a preference."""
    # A launched session exports the chat owner's snapshot; the node login can
    # belong to someone else, so the snapshot wins over the authenticated read.
    snapshot = (os.environ.get("Y_AGENT_LANGUAGE") or "").strip()
    if snapshot:
        click.echo(normalize_language(snapshot))
        return
    payload = api_request("GET", "/api/user-preference", params={"key": key}).json()
    click.echo(normalize_language(payload.get("value")))


@preference_group.command("set")
@click.argument("key", type=click.Choice([LANGUAGE_KEY]), metavar="language")
@click.argument("value", type=_VALUE_CHOICES, metavar="{en|zhs|default}")
def preference_set(key, value):
    """Set a preference; `default` clears it.

    The language drives stored todo fields, agent notices and the web UI:
    `en` (default) or `zhs` (Simplified Chinese). `zh` is accepted as the legacy
    alias of `zhs`.
    """
    if value == "default":
        api_request("DELETE", "/api/user-preference", params={"key": key})
        click.echo(DEFAULT_LANGUAGE)
        return
    value = normalize_language(value)
    api_request("PUT", "/api/user-preference", json={"key": key, "value": value})
    click.echo(value)
