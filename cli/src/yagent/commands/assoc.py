import click

from yagent.api_client import api_request
from yagent.commands.note.import_note import (
    _compute_content_key,
    import_single as import_note_single,
    resolve_content_path,
)
from yagent.commands.entity.import_entity import import_single as import_entity_single
from yagent.commands.link._resolve import looks_like_url, normalize_url, resolve_url_ref


def _resolve_activity_id(id_value):
    """Resolve a link reference to its activity_id.

    - URL: resolve against the link library; reuse the existing activity_id when
      present, otherwise create the link (which yields a fresh activity_id).
    - File path: import it as a page link and return the activity_id.
    - Otherwise: treat id_value as a bare activity_id and return it as-is."""
    if looks_like_url(id_value):
        resolved = resolve_url_ref(id_value, exit_on_missing=False)
        if resolved and resolved.get('activity_id'):
            return resolved['activity_id']
        url = normalize_url(id_value)
        resp = api_request("POST", "/api/link", json={"url": url})
        data = resp.json()
        click.echo(
            f"Created link: {url} -> {data.get('link_id', '?')} activity {data.get('activity_id', '?')}"
        )
        return data.get('activity_id')
    if '/' in id_value or id_value.endswith('.md'):
        resolved_path = resolve_content_path(id_value)
        if not resolved_path.is_file():
            click.echo(f"File not found: {resolved_path}", err=True)
            raise SystemExit(1)
        title = resolved_path.stem
        with resolved_path.open() as f:
            content = f.read()
        resp = api_request("POST", "/api/link/from-page", json={"path": str(resolved_path), "title": title, "content": content})
        data = resp.json()
        activity_id = data.get('activity_id')
        click.echo(f"Imported: {resolved_path} -> {data.get('link_id', '?')}")
        return activity_id
    return id_value


def _local_path(value):
    """Resolve a note reference to a local path, or None when it is a bare note id.

    A reference is a path when it contains '/', ends with '.md', or names an
    existing entry at the $Y_AGENT_HOME root (so a bare directory name still
    resolves)."""
    path = resolve_content_path(value)
    if '/' in value or value.endswith('.md') or path.exists():
        return path
    return None


def _kind_suffix(path):
    """CLI locator suffix for a non-markdown assoc target: ' (dir)', ' (png)', ' (file)'."""
    if path is None:
        return ''
    if path.is_dir():
        return ' (dir)'
    suffix = path.suffix.lstrip('.').lower()
    if suffix == 'md':
        return ''
    return f' ({suffix or "file"})'


def _resolve_note_ref(value, allow_dir=False):
    """Resolve a note reference to (note_id, path); path is None for a bare note id."""
    path = _local_path(value)
    if path is None:
        return value, None
    _content_key, note_id = import_note_single(value, allow_dir=allow_dir)
    if not note_id:
        raise SystemExit(1)
    return note_id, path


def _resolve_entity_id(id_value):
    """If id_value looks like a file path, import it as an entity and return the entity_id.
    Otherwise return id_value as-is."""
    if '/' in id_value or id_value.endswith('.md'):
        entity_id, _note_id = import_entity_single(id_value)
        if not entity_id:
            raise SystemExit(1)
        return entity_id
    return id_value


@click.group("assoc")
def assoc_group():
    """Associate resources with a todo."""
    pass


def _assoc_note_paths(ids, todo):
    failures = []
    for id_value in ids:
        try:
            note_id, path = _resolve_note_ref(id_value, allow_dir=True)
            api_request("POST", "/api/module/note/todo", json={"note_id": note_id, "todo_id": todo})
            click.echo(f"Linked note {note_id} to todo {todo}{_kind_suffix(path)}")
        except (SystemExit, Exception) as e:
            failures.append(id_value)
            click.echo(f"  ! {id_value}: {e}", err=True)

    if failures:
        raise click.ClickException(f"Failed to associate {len(failures)} note(s)")


@assoc_group.command("file")
@click.argument("ids", nargs=-1, required=True)
@click.option("--todo", "-t", required=True, help="Todo ID or global ID to associate with")
def assoc_file(ids, todo):
    """Associate files or directories with a todo. Local paths are relative to $Y_AGENT_HOME; worktree paths use the main repo."""
    _assoc_note_paths(ids, todo)


@assoc_group.command("note")
@click.argument("ids", nargs=-1, required=True)
@click.option("--todo", "-t", required=True, help="Todo ID or global ID to associate with")
def assoc_note(ids, todo):
    """Alias of `assoc file`, kept for existing skills and docs."""
    _assoc_note_paths(ids, todo)


@assoc_group.command("entity")
@click.argument("ids", nargs=-1, required=True)
@click.option("--note", "note_id", default=None, help="Note ID to associate with")
@click.option("--rss", "rss_feed_id", default=None, help="RSS feed ID to associate with")
@click.option("--link", "activity_id", default=None, help="Link activity ID to associate with")
def assoc_entity(ids, note_id, rss_feed_id, activity_id):
    """Associate entities with a note, rss feed, or link. Each ID can be an entity_id or a local file path."""
    targets = [x for x in (note_id, rss_feed_id, activity_id) if x]
    if not targets:
        click.echo("Must provide --note, --rss, or --link", err=True)
        raise SystemExit(1)
    if len(targets) > 1:
        click.echo("Provide only one of --note / --rss / --link", err=True)
        raise SystemExit(1)

    for id_value in ids:
        try:
            entity_id = _resolve_entity_id(id_value)
            if note_id:
                api_request("POST", "/api/entity-note", json={"entity_id": entity_id, "note_id": note_id})
                click.echo(f"Linked entity {entity_id} to note {note_id}")
            elif rss_feed_id:
                api_request("POST", "/api/entity-rss", json={"entity_id": entity_id, "rss_feed_id": rss_feed_id})
                click.echo(f"Linked entity {entity_id} to rss {rss_feed_id}")
            else:
                api_request("POST", "/api/entity-link", json={"entity_id": entity_id, "activity_id": activity_id})
                click.echo(f"Linked entity {entity_id} to link {activity_id}")
        except (SystemExit, Exception) as e:
            click.echo(f"  ! {id_value}: {e}", err=True)


@assoc_group.command("link")
@click.argument("ids", nargs=-1, required=True)
@click.option("--todo", "-t", required=True, help="Todo ID or global ID to associate with")
def assoc_link(ids, todo):
    """Associate links with a todo. Local paths are relative to $Y_AGENT_HOME."""
    activity_ids = []
    for id_value in ids:
        try:
            activity_ids.append(_resolve_activity_id(id_value))
        except (SystemExit, Exception) as e:
            click.echo(f"  ! {id_value}: {e}", err=True)

    if not activity_ids:
        return

    resp = api_request("POST", "/api/link-todo/batch", json={"activity_ids": activity_ids, "todo_id": todo})
    data = resp.json()
    click.echo(f"Associated {data.get('created', 0)}/{len(activity_ids)} links with todo {todo}")


@click.group("unassoc")
def unassoc_group():
    """Remove resource associations from a todo."""
    pass


def _note_id_at_path(value):
    """Return the note_id whose content_key exactly equals the path's key.

    `/api/module/note/at-path` also returns notes under the path prefix, so the
    exact match is picked here."""
    content_key = _compute_content_key(value)
    resp = api_request("GET", "/api/module/note/at-path", params={"content_key": content_key})
    for row in resp.json():
        if row.get("content_key") == content_key:
            return row["note_id"]
    raise click.ClickException(f"Note not found for path: {content_key}")


@unassoc_group.command("file")
@click.argument("path_or_note_id")
@click.option("--todo", "-t", required=True, help="Todo ID or global ID to disassociate from")
def unassoc_file(path_or_note_id, todo):
    """Remove association between a file/directory path (or note ID) and a todo."""
    if _local_path(path_or_note_id) is not None:
        note_id = _note_id_at_path(path_or_note_id)
    else:
        note_id = path_or_note_id
    api_request("POST", "/api/module/note/todo/delete", json={"note_id": note_id, "todo_id": todo})
    click.echo(f"Removed link between note {note_id} and todo {todo}")


@unassoc_group.command("note")
@click.argument("note_id")
@click.option("--todo", "-t", required=True, help="Todo ID or global ID to disassociate from")
def unassoc_note(note_id, todo):
    """Remove association between a note and a todo."""
    api_request("POST", "/api/module/note/todo/delete", json={"note_id": note_id, "todo_id": todo})
    click.echo(f"Removed link between note {note_id} and todo {todo}")


@unassoc_group.command("entity")
@click.argument("entity_id")
@click.option("--note", "note_id", default=None, help="Note ID to disassociate from")
@click.option("--rss", "rss_feed_id", default=None, help="RSS feed ID to disassociate from")
@click.option("--link", "activity_id", default=None, help="Link activity ID to disassociate from")
def unassoc_entity(entity_id, note_id, rss_feed_id, activity_id):
    """Remove association between an entity and a note, rss feed, or link."""
    targets = [x for x in (note_id, rss_feed_id, activity_id) if x]
    if not targets:
        click.echo("Must provide --note, --rss, or --link", err=True)
        raise SystemExit(1)
    if len(targets) > 1:
        click.echo("Provide only one of --note / --rss / --link", err=True)
        raise SystemExit(1)

    if note_id:
        api_request("POST", "/api/entity-note/delete", json={"entity_id": entity_id, "note_id": note_id})
        click.echo(f"Removed link between entity {entity_id} and note {note_id}")
    elif rss_feed_id:
        api_request("POST", "/api/entity-rss/delete", json={"entity_id": entity_id, "rss_feed_id": rss_feed_id})
        click.echo(f"Removed link between entity {entity_id} and rss {rss_feed_id}")
    else:
        api_request("POST", "/api/entity-link/delete", json={"entity_id": entity_id, "activity_id": activity_id})
        click.echo(f"Removed link between entity {entity_id} and link {activity_id}")


@unassoc_group.command("link")
@click.argument("activity_id")
@click.option("--todo", "-t", required=True, help="Todo ID or global ID to disassociate from")
def unassoc_link(activity_id, todo):
    """Remove association between a link activity and a todo."""
    resp = api_request("POST", "/api/link-todo/delete", json={"activity_id": activity_id, "todo_id": todo})
    data = resp.json()
    if data.get("deleted"):
        click.echo(f"Removed association between activity {activity_id} and todo {todo}")
    else:
        click.echo("Association not found")
