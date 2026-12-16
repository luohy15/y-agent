import click

from .vocab import english_vocab_group


@click.group("english")
def english_group():
    """Manage English vocabulary."""
    pass


english_group.add_command(english_vocab_group)
