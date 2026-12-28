"""Subscription provider helpers and window-derived monthly usage (todo 5146).

Subscription providers bill a fixed monthly fee regardless of token volume.
Their token usage lives in `model_usage_window` like every other provider and
is read back by folding the month's day rows. The configured fee stays in the
owner's `model_pricing.flat_subscriptions` preference; no separate snapshot
table is kept.
"""

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from storage.util import _time_filter_tz

_PRICE_SCALE = Decimal("1e-18")

# Sources backed by a subscription provider rather than pay-as-you-go billing.
SUBSCRIPTION_SOURCES = frozenset({"agy", "codex", "grok", "opencode", "vercel"})


def subscription_sources(user_id: int | None = None,
                         flat_subscriptions: dict | None = None) -> set[str]:
    """Subscription providers: the known backends plus configured flat keys."""
    if flat_subscriptions is None and user_id is not None:
        from storage.service import model_pricing

        flat_subscriptions = model_pricing.load_overrides(user_id)["flat_subscriptions"]
    keys = {
        provider.strip() for provider in (flat_subscriptions or {})
        if isinstance(provider, str) and provider.strip()
    }
    return set(SUBSCRIPTION_SOURCES) | keys


def is_subscription_source(provider, flat_subscriptions: dict | None = None) -> bool:
    """True when `provider` is a known subscription backend or a configured flat provider."""
    if not isinstance(provider, str) or not provider:
        return False
    if provider in SUBSCRIPTION_SOURCES:
        return True
    return bool(flat_subscriptions and provider in flat_subscriptions)


def period_bounds(period_start: date) -> tuple[datetime, datetime]:
    """UTC [start, end) of the local calendar month starting at `period_start`."""
    tz = _time_filter_tz()
    start_local = datetime.combine(period_start, time.min, tzinfo=tz)
    end_local = datetime.combine(_next_month(period_start), time.min, tzinfo=tz)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def _next_month(period_start: date) -> date:
    if period_start.month == 12:
        return date(period_start.year + 1, 1, 1)
    return date(period_start.year, period_start.month + 1, 1)


def current_period_start(now: datetime | None = None) -> date:
    """First local day of the month containing `now` (default: now)."""
    tz = _time_filter_tz()
    local = (now or datetime.now(timezone.utc)).astimezone(tz)
    return local.date().replace(day=1)


def parse_month(value: str) -> date:
    """`YYYY-MM` -> the month's first day; ValueError on any other shape."""
    if not isinstance(value, str) or len(value) != 7 or value[4] != "-":
        raise ValueError("month must be YYYY-MM")
    return date.fromisoformat(f"{value}-01")


def effective_unit_price(monthly_fee_usd, total_tokens) -> float | None:
    """USD per token for a flat month, or None when usage is zero/unknown."""
    if monthly_fee_usd is None or isinstance(monthly_fee_usd, bool):
        return None
    if total_tokens is None or isinstance(total_tokens, bool) or total_tokens <= 0:
        return None
    fee = monthly_fee_usd if isinstance(monthly_fee_usd, Decimal) else Decimal(str(monthly_fee_usd))
    if fee < 0:
        return None
    return float((fee / Decimal(int(total_tokens))).quantize(_PRICE_SCALE))


def _flat_fees(user_id: int, flat_subscriptions: dict | None = None) -> dict[str, float]:
    if flat_subscriptions is None:
        from storage.service import model_pricing

        flat_subscriptions = model_pricing.load_overrides(user_id)["flat_subscriptions"]
    fees: dict[str, float] = {}
    for provider, entry in (flat_subscriptions or {}).items():
        if not isinstance(provider, str) or not provider or not isinstance(entry, dict):
            continue
        fee = entry.get("monthly_fee_usd")
        if isinstance(fee, bool) or not isinstance(fee, (int, float)):
            continue
        fees[provider] = float(fee)
    return fees


def _flat_starts(flat_subscriptions: dict | None = None,
                 user_id: int | None = None) -> dict[str, str]:
    """Configured `started_at` local dates per flat subscription provider."""
    if flat_subscriptions is None:
        from storage.service import model_pricing

        if user_id is None:
            return {}
        flat_subscriptions = model_pricing.load_overrides(user_id)["flat_subscriptions"]
    starts: dict[str, str] = {}
    for provider, entry in (flat_subscriptions or {}).items():
        if not isinstance(provider, str) or not provider or not isinstance(entry, dict):
            continue
        start = entry.get("started_at")
        if not isinstance(start, str) or len(start) != 10 or start[4] != "-" or start[7] != "-":
            continue
        try:
            date.fromisoformat(start)
        except ValueError:
            continue
        starts[provider] = start
    return starts


def _month_window_rows(user_id: int, period_start: date) -> list:
    from storage.service import model_usage_window as window_service

    month_end = _next_month(period_start) - timedelta(days=1)
    return window_service.list_for(
        user_id, grain=window_service.GRAIN_DAY,
        from_date=period_start.isoformat(), to_date=month_end.isoformat(),
        limit=1000000,
    )


def monthly_tokens(user_id: int, flat_subscriptions: dict | None = None) -> dict[str, int]:
    """Current local month's subscription tokens per provider from day windows."""
    if flat_subscriptions is None:
        from storage.service import model_pricing

        flat_subscriptions = model_pricing.load_overrides(user_id)["flat_subscriptions"]
    period_start = current_period_start()
    subs = subscription_sources(user_id, flat_subscriptions)
    starts = _flat_starts(flat_subscriptions)
    usage: dict[str, int] = {}
    for row in _month_window_rows(user_id, period_start):
        if row.provider not in subs:
            continue
        start = starts.get(row.provider)
        if start is not None and str(row.usage_date) < start:
            continue
        usage[row.provider] = usage.get(row.provider, 0) + int(row.all_tokens or 0)
    return usage


def list_records(user_id: int, provider: str | None = None,
                 month: str | None = None) -> list[dict]:
    """Window-derived monthly subscription usage records for the CLI."""
    from storage.service import model_pricing

    period_start = parse_month(month) if month else current_period_start()
    flat_subscriptions = model_pricing.load_overrides(user_id)["flat_subscriptions"]
    subs = subscription_sources(user_id, flat_subscriptions)
    fees = _flat_fees(user_id, flat_subscriptions)
    starts = _flat_starts(flat_subscriptions)
    providers = sorted({provider} & subs if provider else subs)
    buckets: dict[str, dict] = {
        name: {
            "input_tokens": 0, "output_tokens": 0,
            "cache_read_tokens": 0, "cache_write_tokens": 0,
            "updated_at": None,
        }
        for name in providers
    }
    for row in _month_window_rows(user_id, period_start):
        if row.provider not in buckets:
            continue
        start = starts.get(row.provider)
        if start is not None and str(row.usage_date) < start:
            continue
        bucket = buckets[row.provider]
        bucket["input_tokens"] += int(row.input_tokens or 0)
        bucket["output_tokens"] += int(row.output_tokens or 0)
        bucket["cache_read_tokens"] += int(row.cache_read_tokens or 0)
        bucket["cache_write_tokens"] += int(row.cache_create_tokens or 0)
        stamp = row.synced_at
        if stamp and (bucket["updated_at"] is None or stamp > bucket["updated_at"]):
            bucket["updated_at"] = stamp
    out = []
    for name in providers:
        bucket = buckets[name]
        total = sum(bucket[key] for key in (
            "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens",
        ))
        fee = fees.get(name)
        unit = effective_unit_price(fee, total)
        out.append({
            "provider": name,
            "month": period_start.strftime("%Y-%m"),
            "period_start": period_start.isoformat(),
            "started_at": starts.get(name),
            "monthly_fee_usd": fee,
            "input_tokens": bucket["input_tokens"],
            "output_tokens": bucket["output_tokens"],
            "cache_read_tokens": bucket["cache_read_tokens"],
            "cache_write_tokens": bucket["cache_write_tokens"],
            "total_tokens": total,
            "unit_price_usd_per_token": unit,
            "price_per_million_usd": (
                float(Decimal(str(unit)) * Decimal(1_000_000)) if unit is not None else None
            ),
            "updated_at": bucket["updated_at"],
        })
    return out
