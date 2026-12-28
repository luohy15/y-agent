"""Provider-neutral hour/day LLM usage windows (todo 4570).

Replaces the old model_usage_daily + model_usage_hourly pair with one
`model_usage_window` table (grain = hour | day, `window_start` timestamptz).
Every `source`, including `openrouter`, is a per-user ledger rollup over
`model_request_usage` (todo 5126). Cost comes from the ledger rows' stored
`cost_usd` / `cost_basis` (real, estimated or unknown).

The API payload keeps the legacy shape (`usage_date`, `usage_hour`, a computed
`all_tokens`, `provider` derived from `model`) so the Bot Usage UI reads the
same rows as before; the stored nullable `duration_ms` / `throughput_tps`
(todo 4577) ride along unchanged.
"""

import os
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional

from loguru import logger

from storage.dto.model_usage_window import ModelUsageWindow
from storage.repository import model_usage_window as repo
from storage.service import subscription_usage
from storage.util import _time_filter_tz, get_utc_iso8601_timestamp, local_today

GRAIN_DAY = "day"
GRAIN_HOUR = "hour"
PERIOD_GRANULARITIES = ("week", "month")

PROVIDER_OPENROUTER = "openrouter"
PROVIDER_DEEPSEEK = "deepseek"
PROVIDER_AGY = "agy"
PROVIDER_INLINE = "inline"
PROVIDER_RELAY = "relay"
PROVIDER_BASETEN = "baseten"
PROVIDER_FIREWORKS = "fireworks"
PROVIDER_OPENCODE = "opencode"
PROVIDER_AIPING = "aiping"
PROVIDER_UNKNOWN = "unknown"

# Sources rolled up from the request ledger. Every source is per-user now,
# including `openrouter` (todo 5126): the account-level analytics pull is
# read-only and never feeds any user's window.
LEDGER_ROLLUP_PROVIDERS = (
    PROVIDER_OPENROUTER, PROVIDER_DEEPSEEK, PROVIDER_AGY, PROVIDER_INLINE, PROVIDER_RELAY,
    PROVIDER_BASETEN, PROVIDER_FIREWORKS, PROVIDER_OPENCODE, PROVIDER_AIPING, PROVIDER_UNKNOWN,
)

# Go-forward window: yesterday + today, so the previous day's final hours are
# repaired after midnight. A backfill may widen it.
FORWARD_DAYS = 2

# --- date / bucket helpers --------------------------------------------------

def _tz():
    return _time_filter_tz()


def day_start_utc(local_date: date) -> datetime:
    """UTC instant of local midnight for `local_date`."""
    return datetime.combine(local_date, time.min, tzinfo=_tz()).astimezone(timezone.utc)


def hour_start_utc(local_date: date, hour: int) -> datetime:
    """UTC instant of a local wall-clock hour start."""
    return datetime.combine(local_date, time(hour), tzinfo=_tz()).astimezone(timezone.utc)


def local_bucket(window_start: datetime) -> tuple[date, int]:
    """(local date, local hour) of a stored UTC bucket start."""
    local = window_start.astimezone(_tz())
    return local.date(), local.hour


def _window_bounds(from_date: Optional[str] = None,
                   to_date: Optional[str] = None) -> tuple[datetime, datetime]:
    """Inclusive local-date bounds as a UTC [start, end) pair."""
    start = day_start_utc(date.fromisoformat(from_date)) if from_date else datetime(1970, 1, 1, tzinfo=timezone.utc)
    end = day_start_utc(date.fromisoformat(to_date) + timedelta(days=1)) if to_date else datetime(2100, 1, 1, tzinfo=timezone.utc)
    return start, end


def _sql_tz_name() -> Optional[str]:
    """Configured IANA zone name, or None when the database cannot resolve one.

    `daily_totals` asks PostgreSQL to bucket rows by local date, so the name
    has to be one it knows. An unset or unrecognized Y_AGENT_TIMEZONE keeps the
    in-Python rollup, which matches the timezone resolution above.
    """
    from dateutil import tz as dateutil_tz

    name = os.getenv("Y_AGENT_TIMEZONE")
    if name and dateutil_tz.gettz(name):
        return name
    return None


def _iso_z(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    value = value.astimezone(timezone.utc)
    return value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"


def _public_user_id(user_id: int) -> str | None:
    from storage.service.user import get_live_public_user_id

    return get_live_public_user_id(user_id)


def derive_model_vendor(model: str) -> str:
    """Map a model id to its vendor ('' when unknown or the '*' aggregate)."""
    if not model or model == "*":
        return ""
    if "/" in model:
        return model.split("/", 1)[0]
    m = model.lower()
    if m.startswith("claude"):
        return "anthropic"
    if m.startswith(("gpt", "o1", "o3", "o4", "chatgpt")):
        return "openai"
    if m.startswith("gemini"):
        return "google"
    if m.startswith("grok"):
        return "x-ai"
    if m.startswith("glm"):
        return "z-ai"
    if m.startswith("deepseek"):
        return "deepseek"
    if m.startswith("qwen"):
        return "qwen"
    if m.startswith(("kimi", "moonshot")):
        return "moonshotai"
    if m.startswith("minimax"):
        return "minimax"
    return ""


def rollup_basis(bases: set[str]) -> str:
    """One cost_basis label for a set of contributing rows.

    `unknown` wins (an unpriced request is in the window), then `estimated`
    when any contribution is an estimate (real + estimated mixed is
    `estimated`, never `real`), and only an all-real set is `real`. An empty
    set (no priced rows, e.g. a subscription-only day) is `unknown`, never
    `real`.
    """
    if not bases or "unknown" in bases:
        return "unknown"
    if "estimated" in bases:
        return "estimated"
    return "real"


# --- entity <-> payload -----------------------------------------------------

def _entity_to_dto(entity) -> ModelUsageWindow:
    local_date, local_hour = local_bucket(entity.window_start)
    all_tokens = (
        int(entity.input_tokens or 0)
        + int(entity.output_tokens or 0)
        + int(entity.cache_read_tokens or 0)
        + int(entity.cache_write_tokens or 0)
    )
    return ModelUsageWindow(
        id=entity.id,
        user_id=entity.user_id,
        usage_date=local_date.isoformat(),
        usage_hour=local_hour if entity.grain == GRAIN_HOUR else None,
        provider=entity.provider,
        backend=entity.backend or "",
        basis=entity.basis or "ledger_rollup",
        model_vendor=derive_model_vendor(entity.model),
        model=entity.model,
        input_tokens=int(entity.input_tokens or 0),
        output_tokens=int(entity.output_tokens or 0),
        cache_create_tokens=int(entity.cache_write_tokens or 0),
        cache_read_tokens=int(entity.cache_read_tokens or 0),
        all_tokens=all_tokens,
        requests=int(entity.requests or 0),
        duration_ms=(
            float(entity.duration_ms) if entity.duration_ms is not None else None
        ),
        throughput_tps=(
            float(entity.throughput_tps) if entity.throughput_tps is not None else None
        ),
        cost=float(entity.cost or 0.0),
        cost_basis=entity.cost_basis or "unknown",
        synced_at=_iso_z(entity.updated_at) or get_utc_iso8601_timestamp(),
        source=entity.provider,
    )


def payload_row(row, tz=None, subscription_sources=frozenset()) -> dict:
    """One window row as the API payload dict.

    Keys and key order match `ModelUsageWindow.to_dict()` minus the internal
    `id` / `user_id`, plus the derived `subscription` boolean (todo 4918), so
    the endpoint can encode the rows as-is (todo 4674). `row` is a
    `repository.list_columns_between` row; `tz` lets a batch resolve the
    display timezone once; `subscription_sources` is the owner's subscription
    source set.
    """
    local = row.window_start.astimezone(tz or _tz())
    input_tokens = int(row.input_tokens or 0)
    output_tokens = int(row.output_tokens or 0)
    cache_create_tokens = int(row.cache_write_tokens or 0)
    cache_read_tokens = int(row.cache_read_tokens or 0)
    return {
        "usage_date": local.date().isoformat(),
        "usage_hour": local.hour if row.grain == GRAIN_HOUR else None,
        "provider": row.provider,
        "backend": row.backend or "",
        "basis": row.basis or "ledger_rollup",
        "model_vendor": derive_model_vendor(row.model),
        "model": row.model,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_create_tokens": cache_create_tokens,
        "cache_read_tokens": cache_read_tokens,
        "all_tokens": input_tokens + output_tokens + cache_read_tokens + cache_create_tokens,
        "requests": int(row.requests or 0),
        "duration_ms": (
            float(row.duration_ms) if row.duration_ms is not None else None
        ),
        "throughput_tps": (
            float(row.throughput_tps) if row.throughput_tps is not None else None
        ),
        "cost": float(row.cost or 0.0),
        "cost_basis": row.cost_basis or "unknown",
        "subscription": row.provider in (subscription_sources or ()),
        "synced_at": _iso_z(row.updated_at) or get_utc_iso8601_timestamp(),
        # Transitional alias for the Bot module published before v68.
        "source": row.provider,
    }


# --- storage passthroughs ---------------------------------------------------

def upsert_rows(user_id: int, rows: list[dict], synced_at: str | None = None) -> int:
    public = _public_user_id(user_id)
    if not public:
        return 0
    updated_at = _parse_iso(synced_at) if synced_at else datetime.now(timezone.utc)
    return repo.upsert_rows(public, rows, updated_at)


def delete_window(user_id: int, provider: str, start: datetime, end: datetime,
                  grain: Optional[str] = None) -> int:
    public = _public_user_id(user_id)
    if not public:
        return 0
    return repo.delete_window(public, provider, start, end, grain)


def _parse_iso(value) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return datetime.now(timezone.utc)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def list_for(user_id: int, grain: str = GRAIN_DAY, provider: Optional[str] = None,
             from_date: Optional[str] = None, to_date: Optional[str] = None,
             limit: int = 100000) -> list[ModelUsageWindow]:
    public = _public_user_id(user_id)
    if not public:
        return []
    start, end = _window_bounds(from_date, to_date)
    rows = repo.list_between(public, start, end, provider=provider, grain=grain, limit=limit)
    return [_entity_to_dto(row) for row in rows]


def list_payload_for(user_id: int, grain: str = GRAIN_DAY, provider: Optional[str] = None,
                     from_date: Optional[str] = None, to_date: Optional[str] = None,
                     limit: int = 100000) -> list[dict]:
    """`list_for`'s window as API payload dicts, built without ORM entities."""
    public = _public_user_id(user_id)
    if not public:
        return []
    start, end = _window_bounds(from_date, to_date)
    rows = repo.list_columns_between(public, start, end, provider=provider, grain=grain, limit=limit)
    tz = _tz()
    subs = subscription_usage.subscription_sources(user_id)
    return [payload_row(row, tz, subs) for row in rows]


def _period_start(local_date: date, granularity: str) -> date:
    """Start of the local week (Monday) or month containing `local_date`."""
    if granularity == "week":
        return local_date - timedelta(days=local_date.weekday())
    if granularity == "month":
        return local_date.replace(day=1)
    raise ValueError(f"unsupported period granularity: {granularity!r}")


def rollup_period_rows(day_rows: list[dict], granularity: str) -> list[dict]:
    """Fold day payload rows into local week/month payload rows (todo 5155).

    The in-Python twin of `repository.period_payload_between`, used when the
    database cannot resolve a configured timezone name. `day_rows` are payload
    dicts shaped like `payload_row`; the result keeps that shape with
    `usage_date` as the period start (Monday date or `YYYY-MM-01`) and
    `usage_hour` null. Rows group by
    `(period, provider, model, backend, basis, cost_basis, timed)` where
    `timed = (throughput_tps is not null and output_tokens > 0)`: counters,
    requests and cost sum; `duration_ms` is a nullable sum; `throughput_tps` is
    the output-token-weighted mean over the group's timed rows and null for the
    untimed group.
    """
    if granularity not in PERIOD_GRANULARITIES:
        raise ValueError(f"unsupported period granularity: {granularity!r}")
    by_key: dict[tuple, dict] = {}
    for row in day_rows:
        period = _period_start(
            date.fromisoformat(str(row["usage_date"])), granularity,
        ).isoformat()
        provider = row.get("provider") or ""
        model = row.get("model") or "*"
        backend = row.get("backend") or ""
        basis = row.get("basis") or "ledger_rollup"
        cost_basis = row.get("cost_basis") or "unknown"
        output_tokens = int(row.get("output_tokens") or 0)
        tps = row.get("throughput_tps")
        timed = tps is not None and output_tokens > 0
        key = (period, provider, model, backend, basis, cost_basis, timed)
        agg = by_key.get(key)
        if agg is None:
            agg = {
                "usage_date": period,
                "provider": provider,
                "model": model,
                "backend": backend,
                "basis": basis,
                "cost_basis": cost_basis,
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_create_tokens": 0,
                "cache_read_tokens": 0,
                "requests": 0,
                "cost": 0.0,
                "duration_ms": None,
                "tps_weighted": 0.0,
                "tps_weight": 0,
                "subscription": False,
                "synced_at": None,
            }
            by_key[key] = agg
        agg["input_tokens"] += int(row.get("input_tokens") or 0)
        agg["output_tokens"] += output_tokens
        agg["cache_create_tokens"] += int(row.get("cache_create_tokens") or 0)
        agg["cache_read_tokens"] += int(row.get("cache_read_tokens") or 0)
        agg["requests"] += int(row.get("requests") or 0)
        agg["cost"] += float(row.get("cost") or 0.0)
        duration = row.get("duration_ms")
        if duration is not None:
            agg["duration_ms"] = (agg["duration_ms"] or 0.0) + float(duration)
        if timed:
            agg["tps_weighted"] += float(tps) * output_tokens
            agg["tps_weight"] += output_tokens
        if row.get("subscription"):
            agg["subscription"] = True
        synced_at = row.get("synced_at")
        if synced_at and (agg["synced_at"] is None or synced_at > agg["synced_at"]):
            agg["synced_at"] = synced_at
    out = []
    for agg in by_key.values():
        input_tokens = agg["input_tokens"]
        output_tokens = agg["output_tokens"]
        cache_create_tokens = agg["cache_create_tokens"]
        cache_read_tokens = agg["cache_read_tokens"]
        out.append({
            "usage_date": agg["usage_date"],
            "usage_hour": None,
            "provider": agg["provider"],
            "backend": agg["backend"],
            "basis": agg["basis"],
            "model_vendor": derive_model_vendor(agg["model"]),
            "model": agg["model"],
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cache_create_tokens": cache_create_tokens,
            "cache_read_tokens": cache_read_tokens,
            "all_tokens": (
                input_tokens + output_tokens + cache_read_tokens + cache_create_tokens
            ),
            "requests": agg["requests"],
            "duration_ms": agg["duration_ms"],
            "throughput_tps": (
                agg["tps_weighted"] / agg["tps_weight"]
                if agg["tps_weight"] > 0 else None
            ),
            "cost": agg["cost"],
            "cost_basis": agg["cost_basis"],
            "subscription": agg["subscription"],
            "synced_at": agg["synced_at"] or get_utc_iso8601_timestamp(),
            "source": agg["provider"],
        })
    out.sort(key=lambda r: (
        r["provider"], r["model"], r["backend"], r["basis"], r["cost_basis"],
        r["throughput_tps"] is None,
    ))
    out.sort(key=lambda r: r["usage_date"], reverse=True)
    return out


def _period_payload_row(row, subscription_sources=frozenset()) -> dict:
    """One SQL period rollup row as the model-daily payload dict shape."""
    input_tokens = int(row.input_tokens or 0)
    output_tokens = int(row.output_tokens or 0)
    cache_create_tokens = int(row.cache_write_tokens or 0)
    cache_read_tokens = int(row.cache_read_tokens or 0)
    usage_date = row.usage_date
    if hasattr(usage_date, "isoformat"):
        usage_date = usage_date.isoformat()
    return {
        "usage_date": usage_date,
        "usage_hour": None,
        "provider": row.provider,
        "backend": row.backend or "",
        "basis": row.basis or "ledger_rollup",
        "model_vendor": derive_model_vendor(row.model),
        "model": row.model,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_create_tokens": cache_create_tokens,
        "cache_read_tokens": cache_read_tokens,
        "all_tokens": input_tokens + output_tokens + cache_read_tokens + cache_create_tokens,
        "requests": int(row.requests or 0),
        "duration_ms": (
            float(row.duration_ms) if row.duration_ms is not None else None
        ),
        "throughput_tps": (
            float(row.throughput_tps) if row.throughput_tps is not None else None
        ),
        "cost": float(row.cost or 0.0),
        "cost_basis": row.cost_basis or "unknown",
        "subscription": row.provider in (subscription_sources or ()),
        "synced_at": _iso_z(row.synced_at) or get_utc_iso8601_timestamp(),
        "source": row.provider,
    }


def list_period_payload_for(user_id: int, granularity: str,
                            provider: Optional[str] = None,
                            from_date: Optional[str] = None,
                            to_date: Optional[str] = None,
                            limit: int = 100000) -> list[dict]:
    """Week/month model usage payload rows folded from day windows (todo 5155).

    Same window/provider semantics as `list_payload_for`, returning one row per
    local period (Monday-start week or first-of-month in the deployment
    timezone) grouped like `period_payload_between`. PostgreSQL folds the rows
    in one query; an unresolvable configured timezone reads the window's day
    rows (unbounded, never truncated by the caller's `limit`), folds them with
    `rollup_period_rows` and slices the folded rows to `limit` like the SQL
    query.
    """
    if granularity not in PERIOD_GRANULARITIES:
        raise ValueError(f"unsupported period granularity: {granularity!r}")
    public = _public_user_id(user_id)
    if not public:
        return []
    start, end = _window_bounds(from_date, to_date)
    subs = subscription_usage.subscription_sources(user_id)
    tz_name = _sql_tz_name()
    if tz_name is None:
        rows = repo.list_columns_between(
            public, start, end, provider=provider, grain=GRAIN_DAY, limit=None,
        )
        tz = _tz()
        return rollup_period_rows(
            [payload_row(row, tz, subs) for row in rows], granularity,
        )[:limit]
    rows = repo.period_payload_between(
        public, start, end, granularity, tz_name, provider=provider, limit=limit,
    )
    return [_period_payload_row(row, subs) for row in rows]


def count_for(user_id: int, grain: str, provider: Optional[str] = None,
              from_date: Optional[str] = None, to_date: Optional[str] = None) -> int:
    public = _public_user_id(user_id)
    if not public:
        return 0
    start, end = _window_bounds(from_date, to_date)
    return repo.count_between(public, start, end, provider=provider, grain=grain)


# --- realtime run rate ------------------------------------------------------

def build_rate(rows: list[ModelUsageWindow], now: datetime) -> dict:
    """Current local-hour average RPM/TPM from stored hour window rows.

    `rows` are the caller's hourly window rows (typically today's). Only rows
    in `now`'s local hour contribute, summed across every source: one writer
    owns each source, so the sum has no double count. `elapsed` is floored to
    whole minutes since the local hour start and held at a floor of 1, so a
    first-minute read does not divide by a fraction. An hour with no row is an
    honest zero, not an error.
    """
    tz = _tz()
    local = now if now.tzinfo else now.replace(tzinfo=tz)
    local = local.astimezone(tz)
    hour_start = datetime.combine(local.date(), time(local.hour), tzinfo=tz)
    elapsed = max(1, int((local - hour_start).total_seconds() // 60))

    requests = 0
    tokens = 0
    synced: list[str] = []
    for row in rows:
        if row.usage_date != local.date().isoformat() or row.usage_hour != local.hour:
            continue
        requests += int(row.requests or 0)
        tokens += int(row.all_tokens or 0)
        if row.synced_at:
            synced.append(row.synced_at)

    return {
        "rpm": requests / elapsed,
        "tpm": tokens / elapsed,
        "requests": requests,
        "tokens": tokens,
        "window_minutes": elapsed,
        "observed_at": get_utc_iso8601_timestamp(),
        "last_synced_at": max(synced) if synced else None,
    }


def read_rate(user_id: int, now: datetime | None = None) -> dict:
    """Window-derived current-hour RPM/TPM for one owner, no external read."""
    tz = _tz()
    local = now or datetime.now(tz)
    if local.tzinfo is None:
        local = local.replace(tzinfo=tz)
    else:
        local = local.astimezone(tz)
    today = local.date().isoformat()
    rows = list_for(user_id, grain=GRAIN_HOUR, from_date=today, to_date=today,
                    limit=100000)
    return build_rate(rows, local)


def _fold_user_usage(rows) -> list[dict]:
    """Fold per-(user, cost_basis) day totals into one summary per user.

    Tokens and requests cover every source; cost and `cost_basis` count priced
    rows only (`cost_basis != 'unknown'`), so an unknown-basis or subscription
    row never poses as paid cost and an unknown-only user keeps cost 0 with
    `unknown` basis. A real + estimated mix rolls up to `estimated`.
    """
    by_user: dict[str, dict] = {}
    for row in rows:
        entry = by_user.setdefault(row.user_id, {
            "all_tokens": 0, "requests": 0, "cost": 0.0, "bases": set(),
        })
        entry["all_tokens"] += int(row.all_tokens or 0)
        entry["requests"] += int(row.requests or 0)
        basis = row.cost_basis or "unknown"
        if basis != "unknown":
            entry["cost"] += float(row.cost or 0.0)
            entry["bases"].add(basis)
    out = []
    for public, entry in by_user.items():
        if "estimated" in entry["bases"]:
            basis = "estimated"
        elif entry["bases"]:
            basis = "real"
        else:
            basis = "unknown"
        out.append({
            "user_id": public,
            "all_tokens": entry["all_tokens"],
            "requests": entry["requests"],
            "cost": round(entry["cost"], 10),
            "cost_basis": basis,
        })
    return out


def users_summary(caller_user_id: int, provider: str | None = None,
                  from_date: str | None = None, to_date: str | None = None) -> list[dict]:
    """Per-user token/request/paid-cost totals for an admin caller (todo 5126).

    Raises `PermissionError` for a non-admin caller. Only the public string
    `user_id` and email are exposed, never the internal integer id.
    """
    from storage.service.user import is_admin, list_users

    if not is_admin(caller_user_id):
        raise PermissionError("admin access required")
    start, end = _window_bounds(from_date, to_date)
    rows = repo.aggregate_users_between(start, end, provider=provider)
    emails = {
        user.user_id: user.email
        for user in list_users()
        if isinstance(user.user_id, str)
    }
    out = [
        {"email": emails.get(entry["user_id"]), **entry}
        for entry in _fold_user_usage(rows)
    ]
    out.sort(key=lambda item: (-item["cost"], -item["all_tokens"], item["user_id"]))
    return out


def _heatmap_window(year: int | None) -> tuple[str, str]:
    """Contribution heatmap range, independent of the Live time filter."""
    if year is not None:
        return f"{year}-01-01", f"{year}-12-31"
    today = local_today()
    y, m = today.year, today.month - 11
    while m <= 0:
        m += 12
        y -= 1
    return date(y, m, 1).isoformat(), today.isoformat()


def daily_totals(user_id: int, year: int | None = None, provider: Optional[str] = None) -> list[dict]:
    """Per-local-day totals over the heatmap window, folded in one SQL query."""
    public = _public_user_id(user_id)
    if not public:
        return []
    from_date, to_date = _heatmap_window(year)
    start, end = _window_bounds(from_date, to_date)
    subs = subscription_usage.subscription_sources(user_id)
    tz_name = _sql_tz_name()
    if tz_name is None:
        rows = repo.list_between(public, start, end, provider=provider, grain=GRAIN_DAY, limit=1000000)
        return _rollup_daily([_entity_to_dto(row) for row in rows], subs)
    return [
        {
            "usage_date": usage_date.isoformat(),
            "all_tokens": int(all_tokens or 0),
            "cost": float(cost or 0.0),
            "requests": int(requests or 0),
            "cost_basis": cost_basis,
        }
        for usage_date, all_tokens, cost, requests, cost_basis
        in repo.daily_totals_between(
            public, start, end, tz_name, provider=provider, subscription_providers=subs,
        )
    ]


def _rollup_daily(rows: list[ModelUsageWindow],
                  subscription_sources=frozenset()) -> list[dict]:
    """In-Python daily rollup, kept for a database with no resolvable zone name.

    Tokens and requests include subscription rows; cost and cost_basis come
    only from non-subscription rows (todo 4918).
    """
    subs = set(subscription_sources or ())
    by_day: dict[str, dict] = {}
    for row in rows:
        agg = by_day.setdefault(row.usage_date, {"all_tokens": 0, "cost": 0.0, "requests": 0, "bases": set()})
        agg["all_tokens"] += row.all_tokens or 0
        agg["requests"] += row.requests or 0
        if row.provider not in subs:
            agg["cost"] += row.cost or 0.0
            agg["bases"].add(row.cost_basis or "unknown")
    return [
        {
            "usage_date": day,
            "all_tokens": agg["all_tokens"],
            "cost": agg["cost"],
            "requests": agg["requests"],
            "cost_basis": rollup_basis(agg["bases"]),
        }
        for day, agg in sorted(by_day.items())
    ]


# --- orchestration ----------------------------------------------------------

def sync(user_id: int, provider: str | None = None,
         *, provider_aliases: dict | None = None,
         flat_subscriptions: dict | None = None) -> dict:
    """Roll the per-user request ledger into the usage windows.

    Every provider, including `openrouter`, is a ledger rollup (todo 5126).
    Only the worker's scheduled sync and explicit CLI commands call this.
    """
    if provider_aliases is None or flat_subscriptions is None:
        from storage.service import model_pricing

        overrides = model_pricing.load_overrides(user_id)
        if provider_aliases is None:
            provider_aliases = overrides["aliases"]
        if flat_subscriptions is None:
            flat_subscriptions = overrides["flat_subscriptions"]
    synced_at = get_utc_iso8601_timestamp()
    last_synced_at = synced_at
    results: list[dict] = []

    rollup_providers: list[str] = []
    if provider is None:
        rollup_providers = list(LEDGER_ROLLUP_PROVIDERS)
        for sub_provider in sorted(subscription_usage.subscription_sources(user_id, flat_subscriptions)):
            if sub_provider not in rollup_providers:
                rollup_providers.append(sub_provider)
    else:
        rollup_providers = [provider]

    if rollup_providers:
        from storage.service import model_usage_backend

        try:
            results.append(model_usage_backend.sync_backend(
                user_id, providers=rollup_providers, synced_at=synced_at,
                flat_subscriptions=flat_subscriptions,
            ))
        except Exception as exc:  # noqa: BLE001 - isolate the rollup failure
            logger.opt(exception=exc).error(
                "usage sync: ledger rollup failed for user {}: {}", user_id, exc,
            )
            results.append({"provider": "ledger", "status": "error",
                            "reason": type(exc).__name__, "rows": 0})

    return {"status": "ok", "results": results, "last_synced_at": last_synced_at}
