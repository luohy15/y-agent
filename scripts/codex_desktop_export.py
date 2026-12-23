#!/usr/bin/env python3
"""Read-only export of one Codex Desktop thread to gzip JSON (todo 4988).

Runs on the Mac (stdlib only). Opens `state_5.sqlite` and
`thread_history_1.sqlite` with SQLite's `mode=ro` URI, so the Codex Desktop
databases are never modified.

Usage:
    python3 codex_desktop_export.py <thread_id> <output.json.gz> [--codex-home DIR]
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path


def _connect_ro(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise SystemExit(f"database not found: {path}")
    uri = f"file:{path}?mode=ro"
    return sqlite3.connect(uri, uri=True)


def export_thread(thread_id: str, codex_home: Path, output: Path) -> dict:
    state_db = _connect_ro(codex_home / "state_5.sqlite")
    history_db = _connect_ro(codex_home / "thread_history_1.sqlite")
    try:
        state_db.row_factory = sqlite3.Row
        thread_row = state_db.execute(
            "SELECT * FROM threads WHERE id = ?", (thread_id,),
        ).fetchone()
        if thread_row is None:
            raise SystemExit(f"thread not found: {thread_id}")
        thread = dict(thread_row)

        item_rows = history_db.execute(
            "SELECT rollout_ordinal, item_type, created_at_ms, item_json"
            " FROM thread_items WHERE thread_id = ? ORDER BY rollout_ordinal ASC",
            (thread_id,),
        ).fetchall()
    finally:
        state_db.close()
        history_db.close()

    items = []
    for ordinal, item_type, created_at_ms, item_json in item_rows:
        try:
            item = json.loads(item_json)
        except (TypeError, ValueError):
            item = item_json
        items.append({
            "ordinal": ordinal,
            "type": item_type,
            "created_at_ms": created_at_ms,
            "item": item,
        })
    return {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "thread": thread,
        "items": items,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export one Codex Desktop thread as gzip JSON.")
    parser.add_argument("thread_id", help="Codex thread id")
    parser.add_argument("output", help="output .json.gz path")
    parser.add_argument(
        "--codex-home", default=os.path.expanduser("~/.codex"),
        help="Codex data directory (default: ~/.codex)",
    )
    args = parser.parse_args(argv)

    output = Path(args.output).expanduser()
    output.parent.mkdir(parents=True, exist_ok=True)
    payload = export_thread(args.thread_id, Path(args.codex_home).expanduser(), output)
    with gzip.open(output, "wt", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False)

    thread = payload["thread"]
    print(
        f"Exported thread {args.thread_id}: {len(payload['items'])} items, "
        f"cwd={thread.get('cwd')!r}, originator={thread.get('originator')!r} -> {output}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
