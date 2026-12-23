"""Import a Codex Desktop thread export into y-agent as a read-only archive chat."""

import click

from agent.codex_desktop import CODEX_DESKTOP_ORIGIN, convert_codex_desktop_export
from agent.codex_desktop_import import (
    ExportLoadError,
    TodoNotFoundError,
    load_export,
    resolve_title,
    resolve_todo,
    upsert_archive,
)
from storage.service.user import get_cli_user_id

NO_MATCH_EXIT_CODE = 3


@click.command("import-codex")
@click.option("--file", "file_path", required=True, type=click.Path(exists=True, readable=True, dir_okay=False),
              help="Gzip JSON export from scripts/codex_desktop_export.py")
@click.option("--todo", "todo_id", default=None, help="Explicit todo id to link (skips auto-match)")
@click.option("--title", default=None, help="Override the chat title (default: thread title)")
@click.option("--require-todo", is_flag=True,
              help="Require a matched todo; print `no_match` and exit 3 without writing when none matches")
@click.option("--dry-run", is_flag=True, help="Convert and report the match without writing")
@click.option("--verbose", "-v", is_flag=True, help="Show detailed information")
def import_codex(file_path: str, todo_id: str | None, title: str | None, require_todo: bool,
                 dry_run: bool, verbose: bool):
    """Import a Codex Desktop thread export as a read-only chat (idempotent)."""
    try:
        payload = load_export(file_path)
    except ExportLoadError as exc:
        raise click.ClickException(str(exc)) from exc
    try:
        archive = convert_codex_desktop_export(payload)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc

    explicit_title = bool((title or "").strip())
    final_title = resolve_title(archive, title)
    user_id = get_cli_user_id()
    try:
        resolved_todo, matched_by = resolve_todo(user_id, archive, todo_id, require_todo=require_todo)
    except TodoNotFoundError as exc:
        raise click.ClickException(str(exc)) from exc
    if require_todo and not resolved_todo:
        click.echo("no_match")
        raise SystemExit(NO_MATCH_EXIT_CODE)

    if verbose:
        click.echo(f"Export: {file_path}")
        click.echo(f"Thread: {archive.thread_id} ({archive.item_count} items, {archive.message_count} messages)")
        click.echo(f"Source title: {archive.title or '(none)'}")
        click.echo(f"Work dir: {archive.work_dir or '(none)'}")
        click.echo(f"Title: {final_title}")

    if dry_run:
        click.echo(
            f"dry-run: thread={archive.thread_id} items={archive.item_count}"
            f" messages={archive.message_count}"
        )
        if resolved_todo:
            click.echo(f"todo: {resolved_todo} (matched_by={matched_by})")
        else:
            click.echo("todo: (none)")
        click.echo("no writes")
        return

    chat_id, created, linked = upsert_archive(
        user_id, archive, final_title, resolved_todo, matched_by,
        explicit_title=explicit_title,
    )
    click.echo(
        f"{'imported' if created else 'updated'} chat {chat_id}:"
        f" origin={CODEX_DESKTOP_ORIGIN} external_id={archive.thread_id}"
        f" messages={archive.message_count}"
    )
    if resolved_todo:
        click.echo(
            f"linked todo {resolved_todo} (matched_by={matched_by}, {'new' if linked else 'existing'})"
        )
    if verbose:
        click.echo(f"create_time={archive.chat.create_time} update_time={archive.chat.update_time}")
