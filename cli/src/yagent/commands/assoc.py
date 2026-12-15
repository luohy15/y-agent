import json

import click
import httpx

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


def _format_relation_rejection(result):
    reason = result.get("reason")
    key = result.get("content_key")
    if reason == "covered_by_dir":
        return f"{key} is already covered by associated directory {result.get('covering_key')}"
    if reason == "duplicate_key":
        return (
            f"{key} duplicates an existing association "
            f"(kept note {result.get('covering_note_id')})"
        )
    return f"relation rejected ({reason})"


def _check_relation(todo, content_key):
    resp = api_request(
        "GET",
        "/api/module/note/todo/check",
        params={"todo_id": todo, "content_key": content_key},
    )
    return resp.json()


def _post_relation(todo, note_id, prune):
    try:
        resp = api_request(
            "POST",
            "/api/module/note/todo",
            json={"note_id": note_id, "todo_id": todo, "prune": prune},
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 409:
            try:
                detail = exc.response.json().get("detail")
            except Exception:
                detail = None
            if isinstance(detail, dict):
                return detail
        raise
    return resp.json()


def _warn_covered(todo, content_key, covered):
    sample = ", ".join(
        str(item.get("content_key") or item.get("note_id")) for item in covered[:5]
    )
    more = f" (+{len(covered) - 5} more)" if len(covered) > 5 else ""
    click.echo(
        f"Warning: directory {content_key} on todo {todo} covers "
        f"{len(covered)} existing file association(s): {sample}{more}",
        err=True,
    )
    click.echo(
        f"Re-run with --prune or run 'y assoc prune --todo {todo} --apply' to remove them.",
        err=True,
    )


def _assoc_note_paths(ids, todo, prune=False):
    failures = []
    for id_value in ids:
        try:
            path = _local_path(id_value)
            if path is not None and path.exists():
                preflight = _check_relation(
                    todo, content_key=_compute_content_key(id_value)
                )
                if not preflight.get("ok"):
                    raise click.ClickException(_format_relation_rejection(preflight))

            note_id, path = _resolve_note_ref(id_value, allow_dir=True)
            result = _post_relation(todo, note_id, prune)
            if not result.get("ok"):
                raise click.ClickException(_format_relation_rejection(result))
            click.echo(f"Linked note {note_id} to todo {todo}{_kind_suffix(path)}")
            if result.get("pruned"):
                click.echo(f"Pruned {result['pruned']} covered association(s).")
            covered = result.get("covered") or []
            if covered and not prune:
                _warn_covered(todo, result.get("content_key"), covered)
        except (SystemExit, Exception) as e:
            failures.append(id_value)
            click.echo(f"  ! {id_value}: {e}", err=True)

    if failures:
        raise click.ClickException(f"Failed to associate {len(failures)} note(s)")


@assoc_group.command("file")
@click.argument("ids", nargs=-1, required=True)
@click.option("--todo", "-t", required=True, help="Todo ID or global ID to associate with")
@click.option("--prune", is_flag=True, help="Remove existing file associations covered when adding a directory")
def assoc_file(ids, todo, prune):
    """Associate files or directories with a todo. Local paths are relative to $Y_AGENT_HOME; worktree paths use the main repo."""
    _assoc_note_paths(ids, todo, prune=prune)


@assoc_group.command("note")
@click.argument("ids", nargs=-1, required=True)
@click.option("--todo", "-t", required=True, help="Todo ID or global ID to associate with")
@click.option("--prune", is_flag=True, help="Remove existing file associations covered when adding a directory")
def assoc_note(ids, todo, prune):
    """Alias of `assoc file`, kept for existing skills and docs."""
    _assoc_note_paths(ids, todo, prune=prune)


@assoc_group.command("prune")
@click.option("--todo", "-t", default=None, help="Todo ID or global ID to limit the scan")
@click.option("--apply", is_flag=True, help="Delete redundant relations (default is a dry run)")
@click.option("--json", "as_json", is_flag=True, help="Print the raw JSON result")
def assoc_prune(todo, apply, as_json):
    """Report or delete redundant todo associations (covered by a directory or duplicate path)."""
    resp = api_request(
        "POST",
        "/api/module/note/todo/prune",
        json={"todo_id": todo, "apply": apply},
    )
    data = resp.json()
    if as_json:
        click.echo(json.dumps(data, indent=2, ensure_ascii=False))
        return
    scope = f"todo {todo}" if todo else "all todos"
    mode = "apply" if apply else "dry-run"
    click.echo(f"Redundant associations ({scope}, {mode}):")
    for field, label in (("covered_by_dir", "covered by directory"), ("duplicate_key", "duplicate key")):
        category = data.get(field) or {}
        click.echo(
            f"  {label}: {category.get('relations', 0)} relation(s) "
            f"across {category.get('todos', 0)} todo(s)"
        )
        for item in category.get("samples") or []:
            if field == "covered_by_dir":
                click.echo(
                    f"    todo {item.get('todo_id')}: {item.get('content_key')} "
                    f"(covered by {item.get('covering_key')}, note {item.get('note_id')})"
                )
            else:
                click.echo(
                    f"    todo {item.get('todo_id')}: {item.get('content_key')} "
                    f"(duplicate of note {item.get('covering_note_id')}, extra note {item.get('note_id')})"
                )
    if apply:
        click.echo(f"Deleted {data.get('deleted', 0)} relation(s).")
    elif data.get("total_relations"):
        click.echo("Dry run only. Re-run with --apply to delete.")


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
    local_path = _local_path(path_or_note_id)
    if local_path is not None:
        note_id = _note_id_at_path(path_or_note_id)
    else:
        note_id = path_or_note_id
    api_request("POST", "/api/module/note/todo/delete", json={"note_id": note_id, "todo_id": todo})
    click.echo(f"Removed link between note {note_id} and todo {todo}")
    if local_path is not None and local_path.is_dir():
        click.echo(
            "Note: file associations previously covered by this directory were not stored "
            "and will not be restored automatically. Re-run 'y assoc file' for any file "
            "that still needs its own link.",
            err=True,
        )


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
