import json
from datetime import datetime, timezone

import click
from tabulate import tabulate

from yagent.api_client import api_request
from yagent.time_filter import collect_time_params, time_filter_options


def _format_due(unix_ms):
    if unix_ms is None:
        return "now"
    return datetime.fromtimestamp(int(unix_ms) / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


@click.group("vocab")
def english_vocab_group():
    """Review and manage the English vocabulary Unknown queue."""
    pass


@english_vocab_group.command("list")
@click.option("--status", "-s", default=None, help="Filter by status (unseen/known/unknown)")
@time_filter_options
@click.option("--limit", "-l", default=50, help="Max results")
@click.option("--offset", default=0, help="Offset")
def vocab_list(
    status,
    on,
    from_,
    to,
    created_on,
    created_from,
    created_to,
    updated_on,
    updated_from,
    updated_to,
    limit,
    offset,
):
    """List vocabulary words. Canonical time field: marked_at."""
    params = {"limit": limit, "offset": offset}
    if status:
        params["status"] = status
    params.update(
        collect_time_params(
            on=on,
            from_=from_,
            to=to,
            created_on=created_on,
            created_from=created_from,
            created_to=created_to,
            updated_on=updated_on,
            updated_from=updated_from,
            updated_to=updated_to,
        )
    )
    resp = api_request("GET", "/api/english/vocab/list", params=params)
    rows = resp.json()
    if not rows:
        click.echo("No vocabulary words found")
        return
    table = []
    for r in rows:
        table.append([
            r.get("word_id"),
            r.get("rank"),
            r.get("word"),
            r.get("status"),
            r.get("marked_at") or "-",
        ])
    click.echo(tabulate(table, headers=["ID", "Rank", "Word", "Status", "Marked At"], tablefmt="simple"))


@english_vocab_group.command("due")
@click.option("--limit", "-l", default=50, help="Max results")
def vocab_due(limit):
    """List Unknown words due for review now."""
    resp = api_request("GET", "/api/english/vocab/review", params={"limit": limit})
    rows = resp.json()
    if not rows:
        click.echo("No words due for review")
        return
    table = []
    for r in rows:
        table.append([
            r.get("word_id"),
            r.get("word"),
            _format_due(r.get("review_due_unix")),
            r.get("review_step"),
        ])
    click.echo(tabulate(table, headers=["ID", "Word", "Due", "Step"], tablefmt="simple"))


def _resolve_unknown_word(arg):
    target = arg.strip().lower()
    params = {"status": "unknown", "limit": 500, "offset": 0}
    while True:
        rows = api_request("GET", "/api/english/vocab/list", params=params).json()
        for r in rows:
            if (
                r.get("word_id") == arg
                or (r.get("word") or "").lower() == target
                or (r.get("display_word") or "").lower() == target
            ):
                return r
        if len(rows) < 500:
            return None
        params["offset"] += 500


@english_vocab_group.command("grade")
@click.argument("word")
@click.option("--again", "grade", flag_value="again")
@click.option("--good", "grade", flag_value="good")
@click.option("--easy", "grade", flag_value="easy")
@click.option("--known", "grade", flag_value="known")
def vocab_grade(word, grade):
    """Grade an Unknown word: --again, --good, --easy or --known."""
    if not grade:
        raise click.UsageError("one of --again, --good, --easy, --known is required")
    row = _resolve_unknown_word(word)
    if row is None:
        raise click.ClickException(f"Unknown word not found: {word}")
    resp = api_request(
        "POST",
        "/api/english/vocab/review/grade",
        json={"word_id": row["word_id"], "grade": grade},
    )
    data = resp.json()
    label = data.get("display_word") or data.get("word")
    if grade == "known":
        click.echo(f"Marked {label} known")
        return
    click.echo(
        f"Graded {label} {grade}: step={data.get('review_step')}"
        f" due={_format_due(data.get('review_due_unix'))}"
    )


@english_vocab_group.command("definition")
@click.argument("word")
def vocab_definition(word):
    """Show or generate the English/Chinese definition of an Unknown word."""
    row = _resolve_unknown_word(word)
    if row is None:
        raise click.ClickException(f"Unknown word not found: {word}")
    resp = api_request(
        "POST",
        "/api/english/vocab/review/definition",
        json={"word_id": row["word_id"]},
    )
    data = resp.json()
    label = data.get("display_word") or data.get("word")
    click.echo(f"Word: {label}")
    click.echo(f"EN: {data.get('definition_en') or '-'}")
    click.echo(f"ZH: {data.get('definition_zh') or '-'}")


@english_vocab_group.command("mark")
@click.argument("words", nargs=-1, required=True)
@click.option("--unknown", "status", flag_value="unknown")
@click.option("--known", "status", flag_value="known")
@click.option("--unseen", "status", flag_value="unseen")
def vocab_mark(words, status):
    """Mark one or more words known / unknown / unseen."""
    if not status:
        raise click.UsageError("one of --unknown, --known, --unseen is required")
    resp = api_request(
        "POST",
        "/api/english/vocab/mark",
        json={"status": status, "words": list(words)},
    )
    rows = resp.json()
    click.echo(f"Marked {len(rows)} word(s) {status}")


@english_vocab_group.command("ignore")
@click.argument("words", nargs=-1)
@click.option("--id", "word_ids", multiple=True, help="Ignore by word_id")
def vocab_ignore(words, word_ids):
    """Soft-ignore words: hide them and block repeated capture."""
    if not words and not word_ids:
        raise click.UsageError("provide at least one word or --id")
    payload = {}
    if words:
        payload["words"] = list(words)
    if word_ids:
        payload["word_ids"] = list(word_ids)
    resp = api_request("POST", "/api/english/vocab/ignore", json=payload)
    rows = resp.json()
    click.echo(f"Ignored {len(rows)} word(s)")


@english_vocab_group.command("import")
@click.option("--dry-run", is_flag=True, help="Preview candidates without writing (default)")
@click.option("--apply", is_flag=True, help="Write the captured candidates and contexts")
@click.option("--json", "as_json", is_flag=True, help="Print JSON")
def vocab_import(dry_run, apply, as_json):
    """Preview or apply inline (yovy translate/lookup) history import."""
    if dry_run and apply:
        raise click.UsageError("--dry-run and --apply are mutually exclusive")
    if apply:
        resp = api_request("POST", "/api/english/vocab/import", json={"apply": True})
    else:
        resp = api_request("GET", "/api/english/vocab/import/preview")
    data = resp.json()
    if as_json:
        click.echo(json.dumps(data, ensure_ascii=False, indent=2))
        return
    click.echo(
        "Inline history:"
        f" records={data.get('records')}"
        f" candidates={data.get('candidates')}"
        f" existing={data.get('existing')}"
        f" new={data.get('new')}"
        f" ignored={data.get('ignored')}"
        f" excluded={data.get('excluded')}"
        f" already_captured={data.get('already_captured')}"
    )
    applied = data.get("applied")
    if applied is not None:
        click.echo(
            "Applied:"
            f" captures={applied.get('captures_created')}"
            f" words_created={applied.get('words_created')}"
            f" words_existing={applied.get('words_existing')}"
            f" skipped_ignored={applied.get('skipped_ignored')}"
            f" skipped_duplicate={applied.get('skipped_duplicate')}"
            f" not_candidate={applied.get('not_candidate')}"
        )
    items = data.get("items") or []
    if items:
        table = []
        for item in items:
            result_text = (item.get("result_text") or "-").replace("\n", " ")
            if len(result_text) > 60:
                result_text = result_text[:57] + "..."
            table.append([
                item.get("state"),
                item.get("display_word"),
                item.get("source"),
                item.get("source_text"),
                result_text,
            ])
        click.echo(tabulate(table, headers=["State", "Word", "Source", "Selection", "Result"], tablefmt="simple"))


@english_vocab_group.command("stats")
def vocab_stats():
    """Show Unknown queue review summary."""
    resp = api_request("GET", "/api/english/vocab/stats")
    data = resp.json()
    next_due = data.get("next_due_unix")
    next_due_text = _format_due(next_due) if next_due is not None else "-"
    click.echo(
        f"Unknown {data.get('unknown_count') or 0}"
        f"  due {data.get('due_count') or 0}"
        f"  next due {next_due_text}"
    )
