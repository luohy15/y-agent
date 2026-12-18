"""Flat subscription monthly unit-price records (todo 4891).

A flat-fee provider bills a fixed monthly fee regardless of token volume, so
its effective unit price is `monthly_fee_usd / total_tokens` over the calendar
month in the deployment timezone: heavier use lowers the price per token. This
service owns the month bounds, the pure unit-price calculation, and the
ledger-derived monthly snapshot (`model_flat_usage`). Window cost allocation
lives in `model_usage_backend`.
"""

from datetime import date, datetime, time, timezone
from decimal import Decimal

from storage.repository import model_flat_usage as repo
from storage.repository import model_request_usage as ledger_repo
from storage.util import _time_filter_tz, format_utc_iso8601

_PRICE_SCALE = Decimal("1e-18")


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


def _unit_price_decimal(monthly_fee_usd, total_tokens) -> Decimal | None:
    if monthly_fee_usd is None or isinstance(monthly_fee_usd, bool):
        return None
    if total_tokens is None or isinstance(total_tokens, bool) or total_tokens <= 0:
        return None
    fee = monthly_fee_usd if isinstance(monthly_fee_usd, Decimal) else Decimal(str(monthly_fee_usd))
    if fee < 0:
        return None
    return (fee / Decimal(int(total_tokens))).quantize(_PRICE_SCALE)


def effective_unit_price(monthly_fee_usd, total_tokens) -> float | None:
    """USD per token for a flat month, or None when usage is zero/unknown."""
    value = _unit_price_decimal(monthly_fee_usd, total_tokens)
    return float(value) if value is not None else None


def _public_user_id(user_id: int) -> str | None:
    from storage.service.user import get_live_public_user_id

    return get_live_public_user_id(user_id)


def _serialize(row) -> dict:
    unit = row.unit_price_usd_per_token
    unit_float = float(unit) if unit is not None else None
    period = row.period_start
    updated = row.updated_at
    if updated is not None and updated.tzinfo is None:
        updated = updated.replace(tzinfo=timezone.utc)
    return {
        "source": row.source,
        "month": period.strftime("%Y-%m"),
        "period_start": period.isoformat(),
        "monthly_fee_usd": float(row.monthly_fee_usd),
        "input_tokens": int(row.input_tokens or 0),
        "output_tokens": int(row.output_tokens or 0),
        "cache_read_tokens": int(row.cache_read_tokens or 0),
        "cache_write_tokens": int(row.cache_write_tokens or 0),
        "total_tokens": int(row.total_tokens or 0),
        "unit_price_usd_per_token": unit_float,
        "price_per_million_usd": (
            float(Decimal(str(unit_float)) * Decimal(1_000_000))
            if unit_float is not None else None
        ),
        "finalized": bool(row.finalized),
        "updated_at": format_utc_iso8601(updated) if updated is not None else None,
    }


def recompute_period(user_id: int, source: str, period_start: date,
                     monthly_fee_usd, *, finalized: bool = False,
                     updated_at: datetime | None = None) -> dict | None:
    """Recompute one flat month from the ledger and upsert its snapshot."""
    public = _public_user_id(user_id)
    if not public:
        return None
    start, end = period_bounds(period_start)
    counters = ledger_repo.counter_totals_between(
        public, start, end, sources=[source],
    )
    total_tokens = sum(counters.values())
    fee = Decimal(str(monthly_fee_usd))
    unit = _unit_price_decimal(fee, total_tokens)
    row = {
        "source": source,
        "period_start": period_start,
        "monthly_fee_usd": fee,
        "input_tokens": counters["input_tokens"],
        "output_tokens": counters["output_tokens"],
        "cache_read_tokens": counters["cache_read_tokens"],
        "cache_write_tokens": counters["cache_write_tokens"],
        "total_tokens": total_tokens,
        "unit_price_usd_per_token": unit,
        "finalized": finalized,
    }
    repo.upsert_row(public, row, updated_at or datetime.now(timezone.utc))
    stored = repo.get_one(public, source, period_start)
    return _serialize(stored) if stored is not None else None


def pending_periods(user_id: int, source: str, before: date) -> list[dict]:
    """Unfinalized months of one flat source closed before `before`."""
    public = _public_user_id(user_id)
    if not public:
        return []
    rows = repo.list_before(public, source, before, finalized=False)
    return [
        {
            "period_start": row.period_start,
            "monthly_fee_usd": row.monthly_fee_usd,
        }
        for row in rows
    ]


def list_records(user_id: int, source: str | None = None,
                 month: str | None = None) -> list[dict]:
    """Stored flat-month snapshots, defaulting to the current local month."""
    public = _public_user_id(user_id)
    if not public:
        return []
    period_start = parse_month(month) if month else current_period_start()
    rows = repo.list_for(public, source=source, period_start=period_start)
    return [_serialize(row) for row in rows]
