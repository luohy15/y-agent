"""Provider-neutral hour/day LLM usage windows (todo 4570).

Replaces the old model_usage_daily + model_usage_hourly pair with one
`model_usage_window` table (grain = hour | day, `window_start` timestamptz).
One writer owns each `source`:

- `openrouter`: the OpenRouter Analytics API (management key). Real USD from
  the provider aggregate; hourly rows are re-bucketed into the configured
  local hour and folded into the local day by the adapter.
- every other source (`deepseek`, `agy`, `inline`, a legacy `relay` pipe):
  a ledger rollup over `model_request_usage`. Cost is estimated from the
  public price catalog, so `cost_basis` is `estimated`, or `unknown` when a
  contributing request had no resolvable price.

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
from storage.service import model_flat_usage as flat_usage
from storage.service import user_preference as user_pref_service
from storage.util import _time_filter_tz, get_utc_iso8601_timestamp, local_today

GRAIN_DAY = "day"
GRAIN_HOUR = "hour"

SOURCE_OPENROUTER = "openrouter"
SOURCE_DEEPSEEK = "deepseek"
SOURCE_AGY = "agy"
SOURCE_INLINE = "inline"
SOURCE_RELAY = "relay"
SOURCE_BASETEN = "baseten"
SOURCE_FIREWORKS = "fireworks"
SOURCE_OPENCODE = "opencode"
SOURCE_AIPING = "aiping"
SOURCE_UNKNOWN = "unknown"

# Sources that have no provider analytics endpoint and are therefore rolled up
# from the request ledger. `openrouter` is added only when analytics produced
# no rows (analytics wins when it did).
LEDGER_ROLLUP_SOURCES = (
    SOURCE_DEEPSEEK, SOURCE_AGY, SOURCE_INLINE, SOURCE_RELAY,
    SOURCE_BASETEN, SOURCE_FIREWORKS, SOURCE_OPENCODE, SOURCE_AIPING, SOURCE_UNKNOWN,
)

# Go-forward window: yesterday + today, so the previous day's final hours are
# repaired after midnight. A backfill may widen it.
FORWARD_DAYS = 2

# Persisted marker of the last analytics pull, mirroring the old CRS cooldown
# (todo 4465). A sync that wrote nothing still records that it ran.
SYNC_STATE_KEY = "model_usage_sync"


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


def derive_provider(model: str) -> str:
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
        source=entity.source,
        basis=entity.basis or "ledger_rollup",
        provider=derive_provider(entity.model),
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
        "source": row.source,
        "basis": row.basis or "ledger_rollup",
        "provider": derive_provider(row.model),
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
        "subscription": row.source in (subscription_sources or ()),
        "synced_at": _iso_z(row.updated_at) or get_utc_iso8601_timestamp(),
    }


# --- storage passthroughs ---------------------------------------------------

def upsert_rows(user_id: int, rows: list[dict], synced_at: str | None = None) -> int:
    public = _public_user_id(user_id)
    if not public:
        return 0
    updated_at = _parse_iso(synced_at) if synced_at else datetime.now(timezone.utc)
    return repo.upsert_rows(public, rows, updated_at)


def delete_window(user_id: int, source: str, start: datetime, end: datetime,
                  grain: Optional[str] = None) -> int:
    public = _public_user_id(user_id)
    if not public:
        return 0
    return repo.delete_window(public, source, start, end, grain)


def _parse_iso(value) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return datetime.now(timezone.utc)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def list_for(user_id: int, grain: str = GRAIN_DAY, source: Optional[str] = None,
             from_date: Optional[str] = None, to_date: Optional[str] = None,
             limit: int = 100000) -> list[ModelUsageWindow]:
    public = _public_user_id(user_id)
    if not public:
        return []
    start, end = _window_bounds(from_date, to_date)
    rows = repo.list_between(public, start, end, source=source, grain=grain, limit=limit)
    return [_entity_to_dto(row) for row in rows]


def list_payload_for(user_id: int, grain: str = GRAIN_DAY, source: Optional[str] = None,
                     from_date: Optional[str] = None, to_date: Optional[str] = None,
                     limit: int = 100000) -> list[dict]:
    """`list_for`'s window as API payload dicts, built without ORM entities."""
    public = _public_user_id(user_id)
    if not public:
        return []
    start, end = _window_bounds(from_date, to_date)
    rows = repo.list_columns_between(public, start, end, source=source, grain=grain, limit=limit)
    tz = _tz()
    subs = flat_usage.subscription_sources(user_id)
    return [payload_row(row, tz, subs) for row in rows]


def count_for(user_id: int, grain: str, source: Optional[str] = None,
              from_date: Optional[str] = None, to_date: Optional[str] = None) -> int:
    public = _public_user_id(user_id)
    if not public:
        return 0
    start, end = _window_bounds(from_date, to_date)
    return repo.count_between(public, start, end, source=source, grain=grain)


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


def daily_totals(user_id: int, year: int | None = None, source: Optional[str] = None) -> list[dict]:
    """Per-local-day totals over the heatmap window, folded in one SQL query."""
    public = _public_user_id(user_id)
    if not public:
        return []
    from_date, to_date = _heatmap_window(year)
    start, end = _window_bounds(from_date, to_date)
    subs = flat_usage.subscription_sources(user_id)
    tz_name = _sql_tz_name()
    if tz_name is None:
        rows = repo.list_between(public, start, end, source=source, grain=GRAIN_DAY, limit=1000000)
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
            public, start, end, tz_name, source=source, subscription_sources=subs,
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
        if row.source not in subs:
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


# --- cooldown ---------------------------------------------------------------

def _stored_last_synced_at(user_id: int, preferences: dict | None = None) -> str | None:
    pref = (
        preferences.get(SYNC_STATE_KEY)
        if preferences is not None else user_pref_service.get_preference(user_id, SYNC_STATE_KEY)
    )
    value = pref.value if pref and isinstance(pref.value, dict) else None
    stored = value.get("last_synced_at") if isinstance(value, dict) else None
    return stored if isinstance(stored, str) and stored else None


def is_within_cooldown(last_synced_at: str | None, if_stale_seconds: int | None,
                       *, now: datetime | None = None) -> bool:
    if if_stale_seconds is None or if_stale_seconds <= 0 or last_synced_at is None:
        return False
    try:
        last = datetime.fromisoformat(last_synced_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    age = (current.astimezone(timezone.utc) - last).total_seconds()
    return 0 <= age < if_stale_seconds


def fresh_sync_marker(source: str | None, if_stale_seconds: int | None,
                      preferences: dict | None = None, *,
                      user_id: int | None = None,
                      now: datetime | None = None) -> str | None:
    """Stored sync marker when a panel auto-sync should skip every writer.

    Only a full sync (`source is None`) with an `if_stale_seconds` window and a
    marker inside it short-circuits; worker, CLI, source-scoped and
    unparameterized calls keep the full path.
    """
    if source is not None:
        return None
    if if_stale_seconds is None or if_stale_seconds <= 0:
        return None
    if preferences is None and user_id is None:
        return None
    stored = _stored_last_synced_at(user_id, preferences)
    if is_within_cooldown(stored, if_stale_seconds, now=now):
        return stored
    return None


def skipped_sync_envelope(last_synced_at: str | None) -> dict:
    """Compatible response for a fresh panel sync that skipped all writers."""
    return {
        "status": "ok",
        "results": [
            {"source": "activity", "status": "skipped"},
            {"source": "ledger", "status": "skipped"},
        ],
        "analytics_skipped": True,
        "last_synced_at": last_synced_at,
        "activity": {"status": "skipped"},
    }


# --- orchestration ----------------------------------------------------------

def _openrouter_falls_back(analytics_skipped: bool, status: str | None,
                           rows: int) -> bool:
    """Whether the ledger rollup may write `openrouter` for this pass.

    Only two cases fall back: analytics cannot run at all (no management key or
    unknown user), or a successful pull genuinely produced zero rows. A cooldown
    skip and a transport/parse error leave the analytics window untouched.
    """
    if analytics_skipped:
        return False
    if status == "unavailable":
        return True
    return status == "ok" and rows == 0


def sync(user_id: int, source: str | None = None,
         if_stale_seconds: int | None = None,
         *, activity_synced: bool = False,
         provider_aliases: dict | None = None,
         flat_subscriptions: dict | None = None,
         preferences: dict | None = None) -> dict:
    """Run the enabled source writers.

    OpenRouter Analytics owns `openrouter`; the request-ledger rollup owns
    every other source. `if_stale_seconds` only skips the analytics HTTP pull;
    the cheap ledger rollup still runs for its own sources. OpenRouter falls
    back to the ledger rollup only when analytics produced no rows (a missing
    management key, or a successful pull with zero rows). A cooldown skip or a
    transport/parse error leaves the analytics window untouched, so a prior
    real `provider_aggregate` reading is never deleted and replaced with an
    estimate.
    """
    del activity_synced  # activity no longer feeds the rollup; kept for callers
    if provider_aliases is None or flat_subscriptions is None:
        from storage.service import model_pricing

        overrides = model_pricing.load_overrides(user_id)
        if provider_aliases is None:
            provider_aliases = overrides["aliases"]
        if flat_subscriptions is None:
            flat_subscriptions = overrides["flat_subscriptions"]
    synced_at = get_utc_iso8601_timestamp()
    stored_last = _stored_last_synced_at(user_id, preferences)
    last_synced_at = stored_last
    analytics_skipped = False
    results: list[dict] = []

    run_analytics = source in (None, SOURCE_OPENROUTER)
    analytics_rows = 0
    analytics_status: str | None = None
    if run_analytics:
        if is_within_cooldown(stored_last, if_stale_seconds):
            analytics_skipped = True
        else:
            from storage.service import model_usage_analytics as analytics

            # Stamp the attempt before the call so a failing API still
            # suppresses repeated pulls inside the cooldown window.
            user_pref_service.upsert_preference(
                user_id, SYNC_STATE_KEY, {"last_synced_at": synced_at},
            )
            last_synced_at = synced_at
            result = analytics.sync_analytics(
                user_id, synced_at=synced_at, provider_aliases=provider_aliases)
            results.append(result)
            analytics_rows = int(result.get("rows") or 0)
            analytics_status = result.get("status")

    rollup_sources: list[str] = []
    if source is None:
        rollup_sources = list(LEDGER_ROLLUP_SOURCES)
        for sub_source in sorted(flat_usage.subscription_sources(user_id, flat_subscriptions)):
            if sub_source not in rollup_sources:
                rollup_sources.append(sub_source)
        if _openrouter_falls_back(analytics_skipped, analytics_status, analytics_rows):
            rollup_sources.append(SOURCE_OPENROUTER)
    elif source != SOURCE_OPENROUTER:
        rollup_sources = [source]

    if rollup_sources:
        from storage.service import model_usage_backend

        try:
            results.append(model_usage_backend.sync_backend(
                user_id, sources=rollup_sources, synced_at=synced_at,
                flat_subscriptions=flat_subscriptions,
            ))
        except Exception as exc:  # noqa: BLE001 - isolate the rollup from analytics
            logger.opt(exception=exc).error(
                "usage sync: ledger rollup failed for user {}: {}", user_id, exc,
            )
            results.append({"source": "ledger", "status": "error",
                            "reason": type(exc).__name__, "rows": 0})

    envelope: dict = {"status": "ok", "results": results}
    if analytics_skipped:
        envelope["analytics_skipped"] = True
    envelope["last_synced_at"] = last_synced_at
    return envelope
