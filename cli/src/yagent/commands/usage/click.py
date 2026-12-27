import click

from .backfill import backfill
from .activity_backfill import backfill_activity
from .credentials_cmd import credentials
from .flat_rate import flat_rate_group
from .limit_history import limit_history
from .limits import limits
from .pricing import pricing_group
from .provider import provider
from .rate import rate
from .sync import sync
from .transcripts import ingest_transcripts
from .users import users


@click.group("usage")
def usage_group():
    """Provider usage: daily + hourly token/cost ingestion (sync/backfill) plus
    direct-from-provider subscription limit-window reads (credentials/limits)."""


usage_group.add_command(sync)
usage_group.add_command(backfill)
usage_group.add_command(backfill_activity)
usage_group.add_command(credentials)
usage_group.add_command(limits)
usage_group.add_command(limit_history)
usage_group.add_command(pricing_group)
usage_group.add_command(flat_rate_group)
usage_group.add_command(rate)
usage_group.add_command(provider)
usage_group.add_command(ingest_transcripts)
usage_group.add_command(users)
