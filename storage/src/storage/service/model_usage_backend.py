"""Ledger rollup into hour/day usage windows (todo 4570, 5146).

The request-detail ledger (`model_request_usage`) is the single measured fact
for every provider. This service folds those rows into `model_usage_window`
rows at both grains over the requested local-day window, deleting and
rewriting its own provider window so a re-run is a pure function of the ledger.

Each window bucket is keyed by `(provider, backend, model)` and every row is
stored with its routing `provider` and `backend` (`''` when the ledger row has
none). Subscription providers are token-only: their windows carry cost 0 and
`unknown` basis, and subscription usage never enters spend.

Honesty rules:
- `requests` counts ledger rows: one measured request per row.
- `cost_usd` is only ever the ledger's estimate from the public catalog for a
  non-subscription provider. A window with any unpriced request records
  `cost_basis='unknown'` rather than presenting the priced remainder as a
  complete figure. Subscription windows are cost 0 with `unknown` basis.
- `model_vendor` is derived from `model` at read time; nothing model-vendor
  specific is stored here.
"""

from datetime import timedelta, timezone

from storage.repository import model_request_usage as ledger_repo
from storage.repository import model_usage_window as window_repo
from storage.service import subscription_usage
from storage.service import model_usage_window as windows
from storage.util import get_utc_iso8601_timestamp, local_today


_COUNTERS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")


def _totals() -> dict:
    return {
        name: 0 for name in _COUNTERS
    } | {"requests": 0, "cost": 0.0, "basis": set(), "duration_ms": 0.0, "timed_output_tokens": 0}


def _fold(rows: list, tz) -> dict[tuple, dict]:
    """Group ledger rows into (grain, window_start, model, backend) buckets.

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
        backend = row.backend or ""
        for grain, start in (
            (windows.GRAIN_DAY, windows.day_start_utc(day)),
            (windows.GRAIN_HOUR, windows.hour_start_utc(day, local.hour)),
        ):
            key = (grain, start, row.model or "*", backend)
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


def _rows_for(provider: str, buckets: dict[tuple, dict], *,
              subscription: bool = False) -> list[dict]:
    out = []
    for (grain, start, model, backend), totals in buckets.items():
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
            "provider": provider,
            "backend": backend,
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
    """Fold SQL hourly aggregate rows into per-provider buckets.

    A SQL row is already one (provider, backend, local hour, model) group, so
    its totals feed the hour bucket and merge into the local day bucket with
    the same counter, duration, throughput and cost_basis rules as `_fold`.
    """
    by_provider: dict[str, dict[tuple, dict]] = {}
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
        backend = row.backend or ""
        buckets = by_provider.setdefault(row.provider, {})
        for grain, start in (
            (windows.GRAIN_DAY, day_start),
            (windows.GRAIN_HOUR, hour_start),
        ):
            bucket = buckets.setdefault((grain, start, row.model, backend), _totals())
            for name in _COUNTERS:
                bucket[name] += int(getattr(row, name) or 0)
            bucket["requests"] += int(row.requests or 0)
            bucket["cost"] += float(row.cost or 0.0)
            bucket["basis"].add(basis)
            bucket["duration_ms"] += float(row.duration_ms or 0.0)
            bucket["timed_output_tokens"] += int(row.timed_output_tokens or 0)
    return by_provider


def _replace_provider_windows(public: str, provider: str, buckets: dict[tuple, dict],
                              start, end, updated_at, *,
                              subscription: bool = False) -> list[dict]:
    rows_out = _rows_for(provider, buckets, subscription=subscription)
    window_repo.replace_window(public, provider, start, end, rows_out, updated_at)
    return rows_out


def sync_backend(user_id: int, providers=None, synced_at: str | None = None, *,
                 flat_subscriptions: dict | None = None,
                 days: int | None = None) -> dict:
    """Rewrite the ledger-rollup windows for `providers`.

    The default window is the two-day (yesterday + today) rollup unless `days`
    widens it for an explicit backfill. Subscription providers are rewritten
    token-only with cost 0 and `unknown` basis.
    """
    synced_at = synced_at or get_utc_iso8601_timestamp()
    public = windows._public_user_id(user_id)
    if not public:
        return {"provider": "ledger", "status": "unavailable", "reason": "unknown_user", "rows": 0}
    if flat_subscriptions is None:
        from storage.service import model_pricing

        flat_subscriptions = model_pricing.load_overrides(user_id)["flat_subscriptions"]
    subscription_set = subscription_usage.subscription_sources(user_id, flat_subscriptions)

    tz = windows._tz()
    tz_name = windows._sql_tz_name()
    today = local_today()
    window_days = max(1, int(days or windows.FORWARD_DAYS))
    first = today - timedelta(days=window_days - 1)
    start = windows.day_start_utc(first)
    end = windows.day_start_utc(today + timedelta(days=1))

    if providers:
        requested = list(dict.fromkeys(providers))
    else:
        requested = list(dict.fromkeys([
            *windows.LEDGER_ROLLUP_PROVIDERS,
            *sorted(subscription_set),
        ]))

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

    agg_rows = None
    if tz_name is not None and requested:
        agg_rows = ledger_repo.aggregate_hourly_between(
            public, start, end, tz_name, providers=requested,
        )
    if agg_rows is not None:
        buckets_by_provider = _fold_hourly(agg_rows)
        for provider in requested:
            _count(_replace_provider_windows(
                public, provider, buckets_by_provider.get(provider, {}),
                start, end, updated_at,
                subscription=provider in subscription_set,
            ))
    else:
        rows = ledger_repo.list_between(public, start, end, providers=requested) \
            if requested else []
        by_provider: dict[str, list] = {provider: [] for provider in requested}
        for row in rows:
            by_provider.setdefault(row.provider, []).append(row)
        for provider in requested:
            _count(_replace_provider_windows(
                public, provider, _fold(by_provider.get(provider) or [], tz),
                start, end, updated_at,
                subscription=provider in subscription_set,
            ))

    return {
        "provider": "ledger",
        "status": "ok",
        "providers": requested,
        "rows": total,
        "daily_rows": daily,
        "hourly_rows": hourly,
    }
