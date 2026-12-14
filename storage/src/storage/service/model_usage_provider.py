"""Read-time provider aggregation over the request ledger (todo 4758).

`model_request_usage.provider` is observed on the request itself, so this
module only reads it: one `(provider, local hour)` fold for the hourly view,
one fold per chat, and an exclusion review whose counterfactual is computed
from the same rows. Nothing here writes. The OpenRouter Analytics provider
dimension is a second, independent reading used only to reconcile a day
(`analytics_day`); it is never written to `model_usage_window`.

Share is the cache-share-monitor metric: `cache_read / (input + cache_read +
cache_write)`, where `input` is fresh (uncached) prompt tokens.
"""

from datetime import date, datetime, timedelta, timezone
from typing import Optional

from loguru import logger

from storage.repository import model_request_usage as ledger_repo
from storage.service import model_usage_window as windows
from storage.service.user import get_live_public_user_id
from storage.util import local_today

# Providers with at least this many requests in the window are eligible to be
# recommended for exclusion: the same floor cache-share-monitor applies to a
# model/hour, so one burst cannot drive the recommendation.
MIN_REVIEW_REQUESTS = 50
# The review never recommends leaving fewer than this many providers.
PROVIDER_FLOOR = 3
# An exclusion must raise the aggregate share by this many percentage points.
MIN_GAIN_PP = 0.5

BACKEND_DSH = "dsh"


def canonical_provider(value: str | None) -> Optional[str]:
    """The provider a stored endpoint tag belongs to, or None.

    A row stores the OpenRouter endpoint tag when the response metadata
    carried one (`morph/fp8`), else the provider name (`Morph`). Aggregation
    groups by the first tag segment, case-folded, so one provider is one
    bucket whatever its endpoint variants.
    """
    if not isinstance(value, str):
        return None
    head = value.strip().split("/", 1)[0].strip()
    return head.casefold() or None


def _int(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def _share(cache_read: int, prompt: int) -> Optional[float]:
    if prompt <= 0:
        return None
    return round(cache_read / prompt, 4)


def _totals() -> dict:
    return {"requests": 0, "input_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0}


def _prompt(total: dict) -> int:
    return total["input_tokens"] + total["cache_read_tokens"] + total["cache_write_tokens"]


def _payload(provider: Optional[str], total: dict) -> dict:
    prompt = _prompt(total)
    return {
        "provider": provider,
        "requests": total["requests"],
        "input_tokens": total["input_tokens"],
        "cache_read_tokens": total["cache_read_tokens"],
        "cache_write_tokens": total["cache_write_tokens"],
        "prompt_tokens": prompt,
        "cache_share": _share(total["cache_read_tokens"], prompt),
    }


def _coverage(rows: list) -> dict:
    """How much of the read traffic carries a provider observation."""
    total = len(rows)
    annotated = sum(1 for row in rows if canonical_provider(row[5]) is not None)
    dsh = [row for row in rows if row[3] == BACKEND_DSH]
    dsh_annotated = sum(1 for row in dsh if canonical_provider(row[5]) is not None)
    return {
        "requests": total,
        "annotated_requests": annotated,
        "unannotated_requests": total - annotated,
        "dsh_requests": len(dsh),
        "dsh_annotated": dsh_annotated,
        "dsh_coverage": round(dsh_annotated / len(dsh), 4) if dsh else None,
    }


def _window_bounds(days: int, day: Optional[str]) -> tuple[datetime, datetime, str]:
    """UTC `[start, end)` of one local day, or the last `days` local days."""
    if day:
        local_date = date.fromisoformat(day)
        return (windows.day_start_utc(local_date),
                windows.day_start_utc(local_date + timedelta(days=1)),
                local_date.isoformat())
    span = max(1, int(days))
    today = local_today()
    first = today - timedelta(days=span - 1)
    return (windows.day_start_utc(first),
            windows.day_start_utc(today + timedelta(days=1)),
            f"{first.isoformat()}..{today.isoformat()}")


def _local_hour(occurred_at: datetime) -> tuple[date, int]:
    when = occurred_at
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return windows.local_bucket(when)


def provider_rows(user_id: int, days: int = 1, day: Optional[str] = None,
                  chat_id: Optional[str] = None) -> dict:
    """Provider x local-hour requests and cache share over one bounded window.

    Rows without an observed provider (every non-dsh path, and a dsh row whose
    response carried no metadata) are counted in the coverage block, not in a
    provider bucket: an unknown upstream is not one provider.
    """
    public = get_live_public_user_id(user_id)
    start, end, label = _window_bounds(days, day)
    if not public:
        return {"window": label, "rows": [], "totals": {}, "coverage": _coverage([])}
    try:
        raw = ledger_repo.list_provider_columns(public, start, end, chat_id=chat_id)
    except Exception as exc:  # noqa: BLE001 - a read failure is reported, not raised
        logger.warning("provider aggregation failed: error={}", type(exc).__name__)
        return {"window": label, "rows": [], "totals": {},
                "coverage": _coverage([]), "error": type(exc).__name__}

    buckets: dict[tuple, dict] = {}
    overall = _totals()
    for row in raw:
        occurred_at, _chat_id, _source, _backend, _model, provider = row[:6]
        counters = row[6:]
        if occurred_at is None:
            continue
        overall["requests"] += 1
        overall["input_tokens"] += _int(counters[0])
        overall["cache_read_tokens"] += _int(counters[1])
        overall["cache_write_tokens"] += _int(counters[2])
        canonical = canonical_provider(provider)
        if canonical is None:
            continue
        local_date, local_hour = _local_hour(occurred_at)
        bucket = buckets.setdefault(
            (local_date, local_hour, canonical),
            {"requests": 0, "input_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0},
        )
        bucket["requests"] += 1
        bucket["input_tokens"] += _int(counters[0])
        bucket["cache_read_tokens"] += _int(counters[1])
        bucket["cache_write_tokens"] += _int(counters[2])

    rows = []
    for (local_date, local_hour, provider), total in sorted(buckets.items()):
        payload = _payload(provider, total)
        payload["usage_date"] = local_date.isoformat()
        payload["usage_hour"] = local_hour
        rows.append(payload)
    return {
        "window": label,
        "rows": rows,
        "totals": _payload(None, overall),
        "coverage": _coverage(raw),
    }


def provider_for_chat(user_id: int, chat_id: str) -> dict:
    """Per-provider requests and share for one chat, with its dsh coverage."""
    public = get_live_public_user_id(user_id)
    if not public:
        return {"chat_id": chat_id, "rows": [], "coverage": _coverage([])}
    try:
        raw = ledger_repo.list_provider_columns(public, chat_id=chat_id)
    except Exception as exc:  # noqa: BLE001 - a read failure is reported, not raised
        logger.warning("provider chat read failed: error={}", type(exc).__name__)
        return {"chat_id": chat_id, "rows": [], "coverage": _coverage([]),
                "error": type(exc).__name__}
    buckets: dict[str, dict] = {}
    for row in raw:
        canonical = canonical_provider(row[5])
        if canonical is None:
            continue
        bucket = buckets.setdefault(canonical, _totals())
        bucket["requests"] += 1
        bucket["input_tokens"] += _int(row[6])
        bucket["cache_read_tokens"] += _int(row[7])
        bucket["cache_write_tokens"] += _int(row[8])
    rows = [_payload(provider, total) for provider, total in sorted(buckets.items())]
    rows.sort(key=lambda item: item["requests"], reverse=True)
    return {"chat_id": chat_id, "rows": rows, "coverage": _coverage(raw)}


def _review_candidates(providers: list[dict], overall: dict) -> dict:
    """Greedy exclusion recommendation from the observed provider mix.

    The worst-share provider is removed one at a time while the aggregate
    share would improve by `MIN_GAIN_PP` and more than `PROVIDER_FLOOR`
    providers remain. The counterfactual is exact for these rows (it drops
    that provider's traffic entirely), so it bounds the real gain rather than
    estimating it. Only providers at or above `MIN_REVIEW_REQUESTS` are
    candidates; the floor counts every observed provider.
    """
    pool = [row for row in providers if row["requests"] >= MIN_REVIEW_REQUESTS]
    available = list(providers)
    prompt = overall["prompt_tokens"]
    cache_read = overall["cache_read_tokens"]
    base = _share(cache_read, prompt)
    excluded = []
    while pool and len(available) > PROVIDER_FLOOR:
        worst = min(pool, key=lambda row: (row["cache_share"] if row["cache_share"]
                                           is not None else 1.0, row["requests"]))
        kept_prompt = prompt - worst["prompt_tokens"]
        kept_cache = cache_read - worst["cache_read_tokens"]
        candidate = _share(kept_cache, kept_prompt)
        if candidate is None or base is None:
            break
        gain = round((candidate - base) * 100.0, 2)
        if gain < MIN_GAIN_PP:
            break
        excluded.append({
            "provider": worst["provider"],
            "requests": worst["requests"],
            "cache_share": worst["cache_share"],
            "gain_pp": gain,
        })
        pool.remove(worst)
        available.remove(worst)
        prompt, cache_read, base = kept_prompt, kept_cache, candidate
    return {"floor": PROVIDER_FLOOR, "min_requests": MIN_REVIEW_REQUESTS,
            "exclude": excluded,
            "kept": [row["provider"] for row in available]}


def _totals_from_buckets(buckets: dict[str, dict]) -> dict:
    total = _totals()
    for bucket in buckets.values():
        for name in total:
            total[name] += bucket[name]
    return total


def provider_totals(user_id: int, days: int = 1, day: Optional[str] = None) -> dict:
    """Per-provider totals and share over one bounded window.

    `overall` covers the annotated rows only, so it is the same denominator the
    review counterfactual uses; `coverage` states how much of the window's
    ledger traffic that represents (the hourly view's own `totals` covers every
    row).
    """
    result = provider_rows(user_id, days=days, day=day)
    buckets: dict[str, dict] = {}
    for row in result["rows"]:
        bucket = buckets.setdefault(row["provider"], _totals())
        bucket["requests"] += row["requests"]
        bucket["input_tokens"] += row["input_tokens"]
        bucket["cache_read_tokens"] += row["cache_read_tokens"]
        bucket["cache_write_tokens"] += row["cache_write_tokens"]
    overall = _payload(None, _totals_from_buckets(buckets))
    providers = [_payload(provider, total) for provider, total in sorted(buckets.items())]
    providers.sort(key=lambda row: (row["cache_share"] if row["cache_share"] is not None
                                    else 1.0, -row["requests"]))
    return {
        "window": result["window"],
        "overall": overall,
        "coverage": result["coverage"],
        "providers": providers,
    }


def review(user_id: int, days: int = 1, day: Optional[str] = None) -> dict:
    """Counterfactual review over the annotated (provider-observed) traffic.

    `overall` covers only rows that carry a provider, so the counterfactual and
    the per-provider `without_share` share one denominator; `coverage` says how
    much of the wider ledger traffic that base represents.
    """
    result = provider_totals(user_id, days=days, day=day)
    overall = result["overall"]
    providers = []
    for row in result["providers"]:
        payload = dict(row)
        without_prompt = overall["prompt_tokens"] - row["prompt_tokens"]
        without_cache = overall["cache_read_tokens"] - row["cache_read_tokens"]
        payload["without_share"] = _share(without_cache, without_prompt)
        providers.append(payload)
    result["providers"] = providers
    result["recommended"] = _review_candidates(providers, overall)
    return result


def analytics_day(day: str) -> dict:
    """One read-only OpenRouter Analytics provider-dimension pull for a local day.

    Used only to reconcile the ledger against the provider's own attribution
    (plan check C4). No window row is written; a missing key or a failed call
    degrades to a bounded status.
    """
    from storage.service import model_usage_analytics as analytics

    return analytics.provider_dimension_totals(days=1, day=day)
