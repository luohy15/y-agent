"""Ledger rollup into hour/day usage windows (todo 4570).

The request-detail ledger (`model_request_usage`) is the single measured fact
for every source without a provider analytics endpoint: `deepseek`, `agy`,
`inline`, and a legacy `relay` pipe still in a bot config. This service folds
those rows into `model_usage_window` rows at both grains over a two-day local
window, deleting and rewriting its own window so a re-run is a pure function
of the ledger.

Honesty rules:
- `requests` counts ledger rows: one measured request per row. This replaces
  the old agy "one per attributed assistant message" count.
- `cost_usd` is only ever the ledger's estimate from the public catalog.
  A window with any unpriced request records `cost_basis='unknown'` rather
  than presenting the priced remainder as a complete figure.
- `provider` is derived from `model` at read time; nothing provider-specific
  is stored here.
"""

from datetime import timedelta, timezone

from storage.repository import model_request_usage as ledger_repo
from storage.repository import model_usage_window as window_repo
from storage.service import model_usage_window as windows
from storage.util import get_utc_iso8601_timestamp, local_today


_COUNTERS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")


def _totals() -> dict:
    return {
        name: 0 for name in _COUNTERS
    } | {"requests": 0, "cost": 0.0, "basis": set(), "duration_ms": 0.0, "timed_output_tokens": 0}


def _fold(rows: list, tz) -> dict[tuple, dict]:
    """Group ledger rows into (grain, window_start, model) buckets.

    Only rows that carry a duration are timed. Throughput divides *timed*
    output tokens by their total gap, never by the whole bucket's output,
    which would inflate it whenever a request had no derivable duration
    (todo 4577).
    """
    buckets: dict[tuple, dict] = {}
    for row in rows:
        when = row.occurred_at
        if when is None:
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        local = when.astimezone(tz)
        day = local.date()
        for grain, start in (
            (windows.GRAIN_DAY, windows.day_start_utc(day)),
            (windows.GRAIN_HOUR, windows.hour_start_utc(day, local.hour)),
        ):
            key = (grain, start, row.model or "*")
            bucket = buckets.setdefault(key, _totals())
            timed = isinstance(row.duration_ms, int) and not isinstance(row.duration_ms, bool) \
                and row.duration_ms > 0
            for name in _COUNTERS:
                value = getattr(row, name, None)
                if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                    bucket[name] += value
                    if timed and name == "output_tokens":
                        bucket["timed_output_tokens"] += value
            bucket["requests"] += 1
            if row.cost_usd is not None:
                bucket["cost"] += float(row.cost_usd)
            bucket["basis"].add(row.cost_basis or "unknown")
            if timed:
                bucket["duration_ms"] += float(row.duration_ms)
    return buckets


def _rows_for(source: str, buckets: dict[tuple, dict]) -> list[dict]:
    out = []
    for (grain, start, model), totals in buckets.items():
        duration_ms = totals["duration_ms"] or None
        throughput = None
        if duration_ms and totals["timed_output_tokens"]:
            throughput = round(totals["timed_output_tokens"] / (duration_ms / 1000.0), 4)
        out.append({
            "grain": grain,
            "window_start": start,
            "source": source,
            "basis": "ledger_rollup",
            "model": model,
            "input_tokens": totals["input_tokens"],
            "output_tokens": totals["output_tokens"],
            "cache_read_tokens": totals["cache_read_tokens"],
            "cache_write_tokens": totals["cache_write_tokens"],
            "requests": totals["requests"],
            "duration_ms": duration_ms,
            "throughput_tps": throughput,
            "cost": round(totals["cost"], 10),
            "cost_basis": windows.rollup_basis(totals["basis"]),
        })
    return out


def sync_backend(user_id: int, sources=None, synced_at: str | None = None, *,
                 refresh_activity: bool = True) -> dict:
    """Rewrite the ledger-rollup windows for `sources` over yesterday + today.

    `refresh_activity` is accepted for callers from the old agy recompute and
    ignored: the rollup reads the ledger directly, not the activity table.
    """
    del refresh_activity
    synced_at = synced_at or get_utc_iso8601_timestamp()
    public = windows._public_user_id(user_id)
    if not public:
        return {"source": "ledger", "status": "unavailable", "reason": "unknown_user", "rows": 0}

    tz = windows._tz()
    today = local_today()
    first = today - timedelta(days=windows.FORWARD_DAYS - 1)
    start = windows.day_start_utc(first)
    end = windows.day_start_utc(today + timedelta(days=1))

    requested = list(sources or windows.LEDGER_ROLLUP_SOURCES)
    rows = ledger_repo.list_between(public, start, end, sources=requested)
    by_source: dict[str, list] = {source: [] for source in requested}
    for row in rows:
        by_source.setdefault(row.source, []).append(row)

    updated_at = windows._parse_iso(synced_at)
    total = 0
    daily = 0
    hourly = 0
    for source in requested:
        source_rows = by_source.get(source) or []
        rows_out = _rows_for(source, _fold(source_rows, tz))
        window_repo.delete_window(public, source, start, end)
        if rows_out:
            window_repo.upsert_rows(public, rows_out, updated_at)
        total += len(rows_out)
        for row in rows_out:
            if row["grain"] == windows.GRAIN_DAY:
                daily += 1
            else:
                hourly += 1

    return {
        "source": "ledger",
        "status": "ok",
        "sources": requested,
        "rows": total,
        "daily_rows": daily,
        "hourly_rows": hourly,
    }
