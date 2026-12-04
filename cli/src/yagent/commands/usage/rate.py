"""`y usage rate [--json]`: window-derived current-hour RPM/TPM.

Reads the current local hour's stored `model_usage_window` rows and divides the
summed requests and tokens by elapsed minutes since the hour start (floored at
1). No relay dashboard, credentials, or external call sits on this path; an
empty hour is an honest `0`.
"""

import json

import click

from storage.service import model_usage_window as rate_service
from storage.service.user import get_cli_user_id


@click.command("rate")
@click.option("--json", "as_json", is_flag=True, help="Output the raw JSON envelope")
def rate(as_json: bool):
    """Show the current local-hour request and token rate."""
    result = rate_service.read_rate(get_cli_user_id())
    if as_json:
        click.echo(json.dumps(result))
        return
    click.echo(
        f"{result['rpm']:.1f} RPM  {result['tpm']:.1f} TPM over "
        f"{result['window_minutes']} min of the current hour"
    )
