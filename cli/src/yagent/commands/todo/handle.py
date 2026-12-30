import click


@click.command("handle")
@click.argument("todo_id")
@click.option("--chat", "chat_id", required=True, help="Retired; accepted for old callers")
def todo_handle(todo_id, chat_id):
    """Retired: the entry chat is derived from the trace's leader/attention chat."""
    click.echo(
        "warning: y todo handle is retired; the entry chat is derived and no handle is stored",
        err=True,
    )
    click.echo(f"Todo {todo_id}: handle retired")
