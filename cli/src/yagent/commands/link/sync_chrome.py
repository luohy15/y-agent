import os
import shutil
import sqlite3
import tempfile
import time
import click
import httpx
from yagent.api_client import api_request


# Chrome timestamps are microseconds since 1601-01-01
CHROME_EPOCH_OFFSET_US = 11644473600 * 1_000_000

# Chrome keeps writing while the DB is copied, so the snapshot is only
# consistent when its journal / WAL sidecars come along. The copy is read
# writable so SQLite can recover a WAL snapshot (a read-only connection cannot
# create the -shm index it needs); that only touches the temp copy.
_COPY_SIDECARS = ("-journal", "-wal")
_LOCAL_SIDECARS = ("-journal", "-wal", "-shm")


def _chrome_to_unix_ms(chrome_us: int) -> int:
    return (chrome_us - CHROME_EPOCH_OFFSET_US) // 1000


def _read_chrome_history(db_path: str, since_ms: int | None = None) -> list[dict]:
    """Read Chrome history from a copied SQLite DB.

    Returns list of dicts: {url, title, timestamp (unix ms)}.
    """
    conn = sqlite3.connect(f"file:{db_path}?mode=rw", uri=True)
    try:
        query = """
            SELECT u.url, u.title, v.visit_time
            FROM visits v
            JOIN urls u ON v.url = u.id
        """
        params: list = []
        if since_ms is not None:
            chrome_since = since_ms * 1000 + CHROME_EPOCH_OFFSET_US
            query += " WHERE v.visit_time > ?"
            params.append(chrome_since)
        query += " ORDER BY v.visit_time ASC"

        rows = conn.execute(query, params).fetchall()
    finally:
        conn.close()

    results = []
    for url, title, visit_time in rows:
        results.append({
            "url": url,
            "title": title or None,
            "timestamp": _chrome_to_unix_ms(visit_time),
        })
    return results


def _get_default_chrome_path() -> str:
    return os.path.expanduser(
        "~/Library/Application Support/Google/Chrome/Default/History"
    )


def _copy_chrome_db(db_path: str, dest: str) -> None:
    """Copy the DB and its present sidecars into `dest`."""
    for suffix in _LOCAL_SIDECARS:
        try:
            os.unlink(dest + suffix)
        except FileNotFoundError:
            pass
    shutil.copy2(db_path, dest)
    for suffix in _COPY_SIDECARS:
        source = db_path + suffix
        if os.path.exists(source):
            shutil.copy2(source, dest + suffix)


def _read_snapshot(db_path: str, since_ms: int | None) -> list[dict]:
    """Read a copy of the live Chrome DB, retrying once on a torn snapshot.

    Chrome may move the file under us mid-copy, which leaves SQLite reporting
    "database disk image is malformed"; one fresh copy usually clears it.
    """
    tmp = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
    tmp.close()
    try:
        last: sqlite3.DatabaseError | None = None
        for attempt in range(2):
            _copy_chrome_db(db_path, tmp.name)
            try:
                return _read_chrome_history(tmp.name, since_ms)
            except sqlite3.DatabaseError as exc:
                last = exc
                if attempt == 0:
                    click.echo(f"Chrome history snapshot unreadable ({exc}), retrying", err=True)
        raise click.ClickException(f"Cannot read Chrome history at {db_path}: {last}") from last
    finally:
        for suffix in ("",) + _LOCAL_SIDECARS:
            try:
                os.unlink(tmp.name + suffix)
            except FileNotFoundError:
                pass


def _upload_batch(batch: list[dict]) -> int:
    resp = api_request("POST", "/api/link/batch", json={"links": batch})
    return resp.json().get("count", 0)


def _is_retryable(exc: httpx.HTTPError) -> bool:
    """A 5xx or transport failure may clear; a 4xx will not."""
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code >= 500
    return True


def _post_batch(batch: list[dict]) -> int:
    """Upload one batch, retrying a transient failure once.

    Safe to retry: the endpoint dedups activities by user and visit timestamp,
    so a batch that already landed inserts nothing the second time.
    """
    try:
        return _upload_batch(batch)
    except httpx.HTTPError as exc:
        if not _is_retryable(exc):
            raise
        click.echo(f"Batch upload failed, retrying: {exc}", err=True)
    return _upload_batch(batch)


@click.command('sync-chrome')
@click.option('--db', '-d', 'db_path', default=None,
              help='Path to Chrome History SQLite file (default: Chrome Default profile)')
@click.option('--since', '-s', 'since_days', default=7, type=int,
              help='Sync history from last N days (default: 7)')
@click.option('--batch-size', '-b', default=500, type=int,
              help='Batch size for DB inserts (default: 500)')
def link_sync_chrome(db_path, since_days, batch_size):
    """Sync browser history from Chrome into links."""
    if not db_path:
        db_path = _get_default_chrome_path()

    if not os.path.exists(db_path):
        click.echo(f"Chrome history not found: {db_path}")
        return

    since_ms = int((time.time() - since_days * 86400) * 1000) if since_days > 0 else None
    entries = _read_snapshot(db_path, since_ms)

    if not entries:
        click.echo("No new history entries found.")
        return

    click.echo(f"Found {len(entries)} history entries from last {since_days} days.")

    # Batch upload via API. A batch that still fails after its retry ends the
    # run with what landed so far and a non-zero exit, so the cron log and the
    # exit status both show the loss instead of a bare traceback.
    total = 0
    for i in range(0, len(entries), batch_size):
        try:
            total += _post_batch(entries[i:i + batch_size])
        except httpx.HTTPError as exc:
            click.echo(f"Synced {total} of {len(entries)} entries before the failure.", err=True)
            raise click.ClickException(f"Batch upload failed: {exc}") from exc

    click.echo(f"Synced {total} links.")
