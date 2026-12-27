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


def _fold_hourly(rows) -> dict[str, dict[tuple, dict]]:
    """Fold SQL hourly aggregate rows into per-source (grain, start, model) buckets.

    A SQL row is already one (source, local hour, model) group, so its totals
    feed the hour bucket and merge into the local day bucket with the same
    counter, duration, throughput and cost_basis rules as `_fold`.
    """
    by_source: dict[str, dict[tuple, dict]] = {}
    for row in rows:
        local_date = row.local_hour.date()
        day_start = windows.day_start_utc(local_date)
        hour_start = windows.hour_start_utc(local_date, row.local_hour.hour)
        if row.has_unknown_basis:
            basis = "unknown"
        elif row.has_estimated_basis:
            basis = "estimated"
        else:
            basis = "real"
        buckets = by_source.setdefault(row.source, {})
        for grain, start in (
            (windows.GRAIN_DAY, day_start),
            (windows.GRAIN_HOUR, hour_start),
        ):
            bucket = buckets.setdefault((grain, start, row.model), _totals())
            for name in _COUNTERS:
                bucket[name] += int(getattr(row, name) or 0)
            bucket["requests"] += int(row.requests or 0)
            bucket["cost"] += float(row.cost or 0.0)
            bucket["basis"].add(basis)
            bucket["duration_ms"] += float(row.duration_ms or 0.0)
            bucket["timed_output_tokens"] += int(row.timed_output_tokens or 0)
    return by_source


def _empty_counters() -> dict:
    return {name: 0 for name in _COUNTERS}


def _counters_by_source(rows) -> dict[str, dict]:
    """Whole-window token totals per source from SQL aggregate rows."""
    out: dict[str, dict] = {}
    for row in rows:
        counters = out.setdefault(row.source, _empty_counters())
        for name in _COUNTERS:
            counters[name] += int(getattr(row, name) or 0)
    return out


def _replace_source_windows(public: str, source: str, buckets: dict[tuple, dict],
                            start, end, updated_at, *,
                            subscription: bool = False) -> list[dict]:
    rows_out = _rows_for(source, buckets, subscription=subscription)
    window_repo.replace_window(public, source, start, end, rows_out, updated_at)
    return rows_out


def _rewrite_subscription_period(public: str, source: str, period_start,
                                 tz, updated_at) -> list[dict]:
    """Replace one subscription source's windows for a whole calendar month."""
    start, end = flat_usage.period_bounds(period_start)
    rows = ledger_repo.list_between(public, start, end, sources=[source])
    return _replace_source_windows(
        public, source, _fold(rows, tz), start, end, updated_at, subscription=True,
    )


def sync_backend(user_id: int, sources=None, synced_at: str | None = None, *,
                 refresh_activity: bool = True,
                 flat_subscriptions: dict | None = None,
                 days: int | None = None) -> dict:
    """Rewrite the ledger-rollup windows for `sources`.

    Non-subscription sources keep the two-day (yesterday + today) rewrite
    unless `days` widens the window for an explicit backfill. A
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
    tz_name = windows._sql_tz_name()
    today = local_today()
    current_period = today.replace(day=1)
    window_days = max(1, int(days or windows.FORWARD_DAYS))
    first = today - timedelta(days=window_days - 1)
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

    def _sql_aggregate(bound_start, bound_end, agg_sources):
        if tz_name is None:
            return None
        return ledger_repo.aggregate_hourly_between(
            public, bound_start, bound_end, tz_name, sources=agg_sources,
        )

    def _apply_subscription_period(period_start, entries, *, finalized: bool) -> None:
        """Rewrite one subscription month from a single ledger scan."""
        bound_start, bound_end = flat_usage.period_bounds(period_start)
        source_names = [source for source, _fee in entries]
        agg_rows = _sql_aggregate(bound_start, bound_end, source_names)
        if agg_rows is None:
            for source, fee in entries:
                flat_usage.recompute_period(
                    user_id, source, period_start, fee,
                    finalized=finalized, updated_at=updated_at,
                    public_id=public, read_back=False,
                )
                _count(_rewrite_subscription_period(
                    public, source, period_start, tz, updated_at,
                ))
            return
        buckets_by_source = _fold_hourly(agg_rows)
        counters_by_source = _counters_by_source(agg_rows)
        for source, fee in entries:
            flat_usage.recompute_period(
                user_id, source, period_start, fee,
                finalized=finalized, updated_at=updated_at,
                counters=counters_by_source.get(source, _empty_counters()),
                public_id=public, read_back=False,
            )
            _count(_replace_source_windows(
                public, source, buckets_by_source.get(source, {}),
                bound_start, bound_end, updated_at, subscription=True,
            ))

    pending_by_period: dict = {}
    if subscription_requested:
        for pending in flat_usage.pending_periods(
            user_id, subscription_requested, current_period, public_id=public,
        ):
            pending_by_period.setdefault(pending["period_start"], []).append(
                (pending["source"], pending["monthly_fee_usd"]),
            )
    for period_start in sorted(pending_by_period):
        _apply_subscription_period(
            period_start, pending_by_period[period_start], finalized=True,
        )
    if subscription_requested:
        _apply_subscription_period(
            current_period,
            [(source, flat_fees.get(source)) for source in subscription_requested],
            finalized=False,
        )

    normal_sources = [source for source in requested if source not in subscription_set]
    agg_rows = _sql_aggregate(start, end, normal_sources) if normal_sources else None
    if agg_rows is not None:
        buckets_by_source = _fold_hourly(agg_rows)
        for source in normal_sources:
            _count(_replace_source_windows(
                public, source, buckets_by_source.get(source, {}),
                start, end, updated_at,
            ))
    else:
        rows = ledger_repo.list_between(public, start, end, sources=normal_sources) \
            if normal_sources else []
        by_source: dict[str, list] = {source: [] for source in normal_sources}
        for row in rows:
            by_source.setdefault(row.source, []).append(row)

        for source in normal_sources:
            source_rows = by_source.get(source) or []
            _count(_replace_source_windows(
                public, source, _fold(source_rows, tz), start, end, updated_at,
            ))

    return {
        "source": "ledger",
        "status": "ok",
        "sources": requested,
        "rows": total,
        "daily_rows": daily,
        "hourly_rows": hourly,
    }
