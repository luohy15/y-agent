"""Ledger rollup into hour/day usage windows (todo 4570).

The request-detail ledger (`model_request_usage`) is the single measured fact
for every source without a provider analytics endpoint: `deepseek`, `agy`,
`inline`, and a legacy `relay` pipe still in a bot config. This service folds
those rows into `model_usage_window` rows at both grains over a two-day local
window, deleting and rewriting its own window so a re-run is a pure function
of the ledger.

Subscription sources (`model_flat_usage.subscription_sources`: configured
`model_pricing.flat_subscriptions` keys plus the known subscription backends,
todos 4891, 4918) use a month-level writer instead: each sync recomputes the
current local month's token snapshot (`model_flat_usage`) and rewrites the
whole month's windows from the ledger with cost 0 and `unknown` basis, and a
month that closed since the previous sync is finalized from its stored fee
snapshot and rewritten token-only. Subscription usage never enters spend.

Honesty rules:
- `requests` counts ledger rows: one measured request per row. This replaces
  the old agy "one per attributed assistant message" count.
- `cost_usd` is only ever the ledger's estimate from the public catalog for a
  non-subscription source. A window with any unpriced request records
  `cost_basis='unknown'` rather than presenting the priced remainder as a
  complete figure. Subscription windows are cost 0 with `unknown` basis.
- `provider` is derived from `model` at read time; nothing provider-specific
  is stored here.
"""

from datetime import timedelta, timezone

from storage.repository import model_request_usage as ledger_repo
from storage.repository import model_usage_window as window_repo
from storage.service import model_flat_usage as flat_usage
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


def _rows_for(source: str, buckets: dict[tuple, dict], *,
              subscription: bool = False) -> list[dict]:
    out = []
    for (grain, start, model), totals in buckets.items():
        duration_ms = totals["duration_ms"] or None
        throughput = None
        if duration_ms and totals["timed_output_tokens"]:
            throughput = round(totals["timed_output_tokens"] / (duration_ms / 1000.0), 4)
        if subscription:
            cost = 0.0
            cost_basis = "unknown"
        else:
            cost = round(totals["cost"], 10)
            cost_basis = windows.rollup_basis(totals["basis"])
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
            "cost": cost,
            "cost_basis": cost_basis,
        })
    return out


def _rewrite_subscription_period(public: str, source: str, period_start,
                                 tz, updated_at) -> list[dict]:
    """Replace one subscription source's windows for a whole calendar month."""
    start, end = flat_usage.period_bounds(period_start)
    rows = ledger_repo.list_between(public, start, end, sources=[source])
    rows_out = _rows_for(source, _fold(rows, tz), subscription=True)
    window_repo.delete_window(public, source, start, end)
    if rows_out:
        window_repo.upsert_rows(public, rows_out, updated_at)
    return rows_out


def sync_backend(user_id: int, sources=None, synced_at: str | None = None, *,
                 refresh_activity: bool = True,
                 flat_subscriptions: dict | None = None) -> dict:
    """Rewrite the ledger-rollup windows for `sources`.

    Non-subscription sources keep the two-day (yesterday + today) rewrite. A
    subscription source (`flat_subscriptions` keys plus known subscription
    backends) gets a monthly token snapshot recomputed and its whole
    current-month windows rewritten token-only; any earlier unfinalized month
    is finalized from its stored fee snapshot and rewritten too.
    `refresh_activity` is accepted for callers from the old agy recompute and
    ignored: the rollup reads the ledger directly, not the activity table.
    """
    del refresh_activity
    synced_at = synced_at or get_utc_iso8601_timestamp()
    public = windows._public_user_id(user_id)
    if not public:
        return {"source": "ledger", "status": "unavailable", "reason": "unknown_user", "rows": 0}
    if flat_subscriptions is None:
        from storage.service import model_pricing

        flat_subscriptions = model_pricing.load_overrides(user_id)["flat_subscriptions"]
    flat_fees: dict[str, float] = {}
    for source, entry in (flat_subscriptions or {}).items():
        if not isinstance(source, str) or not source or not isinstance(entry, dict):
            continue
        fee = entry.get("monthly_fee_usd")
        if isinstance(fee, bool) or not isinstance(fee, (int, float)):
            continue
        flat_fees[source] = float(fee)
    subscription_set = flat_usage.subscription_sources(user_id, flat_subscriptions)

    tz = windows._tz()
    today = local_today()
    current_period = today.replace(day=1)
    first = today - timedelta(days=windows.FORWARD_DAYS - 1)
    start = windows.day_start_utc(first)
    end = windows.day_start_utc(today + timedelta(days=1))

    if sources:
        requested = list(sources)
    else:
        requested = list(dict.fromkeys([
            *windows.LEDGER_ROLLUP_SOURCES,
            *sorted(subscription_set),
        ]))
    subscription_requested = [source for source in requested if source in subscription_set]

    updated_at = windows._parse_iso(synced_at)
    total = 0
    daily = 0
    hourly = 0

    def _count(rows_out: list[dict]) -> None:
        nonlocal total, daily, hourly
        total += len(rows_out)
        for row in rows_out:
            if row["grain"] == windows.GRAIN_DAY:
                daily += 1
            else:
                hourly += 1

    for source in subscription_requested:
        for pending in flat_usage.pending_periods(user_id, source, current_period):
            flat_usage.recompute_period(
                user_id, source, pending["period_start"],
                pending["monthly_fee_usd"], finalized=True, updated_at=updated_at,
            )
            _count(_rewrite_subscription_period(
                public, source, pending["period_start"], tz, updated_at,
            ))

    for source in subscription_requested:
        flat_usage.recompute_period(
            user_id, source, current_period, flat_fees.get(source),
            finalized=False, updated_at=updated_at,
        )
        _count(_rewrite_subscription_period(
            public, source, current_period, tz, updated_at,
        ))

    normal_sources = [source for source in requested if source not in subscription_set]
    rows = ledger_repo.list_between(public, start, end, sources=normal_sources) \
        if normal_sources else []
    by_source: dict[str, list] = {source: [] for source in normal_sources}
    for row in rows:
        by_source.setdefault(row.source, []).append(row)

    for source in normal_sources:
        source_rows = by_source.get(source) or []
        rows_out = _rows_for(source, _fold(source_rows, tz))
        window_repo.delete_window(public, source, start, end)
        if rows_out:
            window_repo.upsert_rows(public, rows_out, updated_at)
        _count(rows_out)

    return {
        "source": "ledger",
        "status": "ok",
        "sources": requested,
        "rows": total,
        "daily_rows": daily,
        "hourly_rows": hourly,
    }
