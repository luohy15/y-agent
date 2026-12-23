"""Import a Codex Desktop thread export into y-agent as a read-only archive chat."""

import gzip
import json

import click
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from agent.codex_desktop import (
    CODEX_DESKTOP_BACKEND,
    CODEX_DESKTOP_ORIGIN,
    MAC_EXECUTION_TARGET,
    convert_codex_desktop_export,
    prompt_todo_ids,
    todo_id_from_cwd,
)
from storage.database.base import get_db
from storage.dto.chat import Chat
from storage.repository import chat_todo_link as link_repo
from storage.repository.chat import _extract_search_text, _extract_title
from storage.service import todo as todo_service
from storage.service.chat import CHAT_ID_CREATE_ATTEMPTS, new_chat_id
from storage.service.user import get_cli_user_id
from storage.util import get_unix_timestamp, get_utc_iso8601_timestamp
from yagent.config import config  # noqa: F401 - triggers DB init

NO_MATCH_EXIT_CODE = 3


def _load_export(path: str) -> dict:
    try:
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError) as exc:
        raise click.ClickException(f"Failed to read export {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise click.ClickException("Export root must be a JSON object")
    return payload


def _existing_todo(user_id: int, token: str):
    todo = todo_service.get_todo(user_id, token)
    if todo is None or todo.status == "deleted":
        return None
    return todo


def _resolve_todo(user_id: int, archive, explicit_todo: str | None, *, require_todo: bool = False):
    """Match order: explicit --todo > cwd > prompt path; todo must exist (incl. completed)."""
    if explicit_todo:
        todo = _existing_todo(user_id, explicit_todo)
        if todo is None:
            if require_todo:
                return None, None
            raise click.ClickException(f"Todo not found: {explicit_todo}")
        return todo.todo_id, "manual"
    cwd_match = todo_id_from_cwd(archive.work_dir)
    if cwd_match:
        candidate, matched_by = cwd_match
        todo = _existing_todo(user_id, candidate)
        if todo is not None:
            return todo.todo_id, matched_by
    texts = [
        message.content
        for message in archive.chat.messages
        if message.role == "user" and isinstance(message.content, str)
    ]
    for candidate in prompt_todo_ids(texts):
        todo = _existing_todo(user_id, candidate)
        if todo is not None:
            return todo.todo_id, "prompt_path"
    return None, None


def _params(user_id: int, chat: Chat, title: str, archive, updated_unix: int) -> dict:
    return {
        "uid": user_id,
        "cid": chat.id,
        "title": title,
        "eid": archive.thread_id,
        "backend": CODEX_DESKTOP_BACKEND,
        "origin": CODEX_DESKTOP_ORIGIN,
        "et": MAC_EXECUTION_TARGET,
        "jc": json.dumps(chat.to_dict()),
        "st": _extract_search_text(chat),
        "ca": archive.chat.create_time,
        "cau": archive.created_at_ms,
        "ua": chat.update_time,
        "uau": updated_unix,
    }


def _insert_chat(session, params: dict) -> None:
    session.execute(
        text(
            "INSERT INTO chat (user_id, chat_id, title, external_id, backend, origin,"
            " execution_target, json_content, search_text, created_at, updated_at,"
            " created_at_unix, updated_at_unix)"
            " VALUES (:uid, :cid, :title, :eid, :backend, :origin, :et, :jc, :st,"
            " :ca, :ua, :cau, :uau)"
        ),
        params,
    )


def _update_chat(session, params: dict) -> None:
    session.execute(
        text(
            "UPDATE chat SET title = :title, external_id = :eid, backend = :backend,"
            " origin = :origin, execution_target = :et, json_content = :jc,"
            " search_text = :st, updated_at = :ua, updated_at_unix = :uau"
            " WHERE user_id = :uid AND chat_id = :cid"
        ),
        params,
    )


def _upsert_archive(user_id: int, archive, title: str, todo_id: str | None,
                    matched_by: str | None) -> tuple[str, bool, bool]:
    """Insert or update the archive chat and link it once. Returns (chat_id, created, linked)."""
    chat = archive.chat
    chat.update_time = get_utc_iso8601_timestamp()
    updated_unix = get_unix_timestamp()

    with get_db() as session:
        existing = session.execute(
            text(
                "SELECT chat_id FROM chat WHERE user_id = :uid AND origin = :origin"
                " AND external_id = :eid ORDER BY id ASC LIMIT 1"
            ),
            {"uid": user_id, "origin": CODEX_DESKTOP_ORIGIN, "eid": archive.thread_id},
        ).scalar()
        if existing:
            chat.id = existing
            _update_chat(session, _params(user_id, chat, title, archive, updated_unix))
            chat_id, created = existing, False
        else:
            last_exc = None
            chat_id = None
            for _ in range(CHAT_ID_CREATE_ATTEMPTS):
                chat.id = new_chat_id(user_id)
                params = _params(user_id, chat, title, archive, updated_unix)
                try:
                    with session.begin_nested():
                        _insert_chat(session, params)
                    last_exc = None
                    chat_id = chat.id
                    break
                except IntegrityError as exc:
                    last_exc = exc
            if last_exc is not None or chat_id is None:
                raise RuntimeError(
                    f"Failed to import chat with a unique chat_id after {CHAT_ID_CREATE_ATTEMPTS} attempts"
                ) from last_exc
            created = True

        linked = False
        if todo_id:
            linked = link_repo.create(
                user_id, chat_id, todo_id, matched_by or "manual", session=session,
            )
        return chat_id, created, linked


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
    payload = _load_export(file_path)
    try:
        archive = convert_codex_desktop_export(payload)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc

    final_title = (title or "").strip() or archive.title or _extract_title(archive.chat) or archive.thread_id
    user_id = get_cli_user_id()
    resolved_todo, matched_by = _resolve_todo(user_id, archive, todo_id, require_todo=require_todo)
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

    chat_id, created, linked = _upsert_archive(
        user_id, archive, final_title, resolved_todo, matched_by,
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
