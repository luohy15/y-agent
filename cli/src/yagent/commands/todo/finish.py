import click
from yagent.api_client import api_request


@click.command('finish')
@click.argument('todo_id')
@click.option('--result', default=None,
              help='One-paragraph closing summary appended to progress as a Result: line')
def todo_finish(todo_id, result):
    """Mark a todo as completed."""
    if result is not None and not " ".join(result.split()):
        raise click.UsageError("--result must be a non-empty paragraph")
    body = {"todo_id": todo_id, "status": "completed"}
    if result is not None:
        body["result"] = result
    resp = api_request("POST", "/api/todo/status", json=body)
    todo = resp.json()
    click.echo(f"Completed todo '{todo['name']}' ({todo['todo_id']})")
