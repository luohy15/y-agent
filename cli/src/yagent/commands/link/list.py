import json
from datetime import datetime

import click
from yagent.api_client import api_request
from yagent.time_filter import collect_time_params, time_filter_options
from yagent.time_util import _get_configured_tz

PAGE_SIZE = 200


@click.command('list')
@click.option('--query', '-q', default=None, help='Search by URL or title')
@time_filter_options
@click.option('--limit', '-l', 'max_items', default=10000, help='Max activities to print')
@click.option('--todo', '-t', default=None, help='Filter by todo ID or global ID')
@click.option('--downloaded/--not-downloaded', default=None, help='Filter by downloaded status')
@click.option('--source', default=None, help='Filter by source channel: sync / rss / fetch')
@click.option('--tag', default=None, help='Filter by tag')
@click.option('--show-id', is_flag=True, default=False, help='Show activity_id in output')
@click.option('--json', 'as_json', is_flag=True,
              help='Print the collected items array as one JSON line')
def link_list(query, on, from_, to, created_on, created_from, created_to,
              updated_on, updated_from, updated_to, max_items, todo, downloaded, source, tag, show_id,
              as_json):
    """List browser history links. Canonical time field: visit timestamp.

    Pages through /api/link/list internally (200 per request) and prints at most
    the requested count. Human lines are `[YYYY-MM-DD HH:MM] <title> <url>` in the
    configured local timezone. `--json` prints the items array as one JSON line
    (`timestamp` is epoch milliseconds).

    Use `-q/--query <url>` to look up a saved link, `-t/--todo <id>` to list the
    links related to a todo, `--tag <tag>` to filter by tag, and `--show-id` to
    print each activity_id (the id `y tag add link <activity_id> <tag>` takes).
    """
    base_params = {}
    if query is not None:
        base_params["query"] = query
    if todo is not None:
        base_params["todo_id"] = todo
    if downloaded is not None:
        base_params["downloaded"] = "true" if downloaded else "false"
    if source is not None:
        base_params["source"] = source
    if tag is not None:
        base_params["tag"] = tag
    base_params.update(collect_time_params(
        on=on, from_=from_, to=to,
        created_on=created_on, created_from=created_from, created_to=created_to,
        updated_on=updated_on, updated_from=updated_from, updated_to=updated_to,
    ))

    links = []
    if max_items > 0:
        page = 1
        while len(links) < max_items:
            params = {**base_params, "page": page, "page_size": PAGE_SIZE}
            resp = api_request("GET", "/api/link/list", params=params)
            payload = resp.json()
            items = payload.get("items", [])
            links.extend(items)
            total_pages = payload.get("total_pages", 0)
            if not items or page >= total_pages:
                break
            page += 1
        links = links[:max_items]

    if as_json:
        click.echo(json.dumps(links))
        return
    if not links:
        click.echo("No links found")
        return

    for link in links:
        local_tz = _get_configured_tz()
        time = datetime.fromtimestamp(link["timestamp"] / 1000, tz=local_tz).strftime("%Y-%m-%d %H:%M")
        title = link.get("title") or "-"
        if show_id:
            click.echo(f"[{time}] ({link['activity_id']}) {title} {link['base_url']}")
        else:
            click.echo(f"[{time}] {title} {link['base_url']}")
