"""Durable subscription limit-window history (todo 3717, provider-neutral todo 4570).

Every refresh that actually runs leaves a `subscription_limit_attempt` row;
success is `error IS NULL`. A successful attempt also leaves one account-level
observation (`window_kind IS NULL`, carrying state / plan / limit_reached /
error) per provider account, plus one observation per reported window
(`used_percent`, `reset_at`, `window_minutes`). A provider that reports an
error or no windows still gets its account row; an expected reader absent from
the envelope is recorded as `state='missing'`. A failed attempt may still
carry provider observations supplied explicitly (the server-side OpenCode Go
read runs even when the VM is asleep); those rows are readable history but do
not participate in the derived Live snapshot.

Freshness describes the source against the attempt stamp, at read time, and
is never stored. It is not "how fresh is this row right now".
`attempted_at` is the attempt's start. A source time up to
ATTEMPT_WINDOW_SECONDS after that stamp is labelled as inside the allowance,
not as proof the attempt was still running. A null or unparseable source time
is `unknown`; a source time past the allowance is `future`; only an
`available` row can be `fresh` or `stale`.

Reset identity is the exact reset_at value. A null reset is its own group and
is never merged with a known reset or inferred from the window length.

`latest_snapshot` derives the Live read from the newest successful attempt
instead of the retired `usage_limits_latest` preference, leaving one source of
truth.
"""

import os
from datetime import date, datetime, time, timedelta, timezone

from storage.repository import model_usage_limit_history as repo
from storage.service import model_usage_window as window_service
from storage.service.model_usage_limits import (
    DEFAULT_TTL_SECONDS,
    READ_FRESH_SECONDS,
    _remaining_percent,
    _valid_percent,
    _freshness as _snapshot_freshness,
)
from storage.util import _time_filter_tz

# The readers a successful envelope is expected to cover. An absent one is
# recorded as missing rather than dropped.
EXPECTED_READERS = ("agy", "codex", "grok")
_READER_PROVIDER = {"agy": "google", "codex": "openai", "grok": "xai"}

# errors[].origin -> the reader that error belongs to. An unmatched origin
# leaves the missing row's error NULL.
_ERROR_ORIGIN_READER = {
    "agy_usage_cli": "agy",
    "codex_usage_api": "codex",
    "xai_billing_credits": "grok",
}

_WINDOW_KINDS = ("five_hour", "one_week", "billing_period", "monthly")
_WINDOW_MINUTES = {"five_hour": 300, "one_week": 10080, "daily": 1440, "monthly": 43200}

MAX_RANGE_DAYS = 31
MAX_OBSERVATIONS = 60_000
MAX_ATTEMPTS = 60_000

RANGE_TOO_LARGE = "range_too_large"

ATTEMPT_WINDOW_SECONDS = 60


class RangeTooLarge(ValueError):
    """The requested window is wider than 31 days or holds more rows than the cap."""

    def __init__(self):
        super().__init__(RANGE_TOO_LARGE)


def _parse_utc(value) -> datetime | None:
    """Parse an ISO timestamp into an aware UTC datetime, or None."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def _freshness(state: str, observed_at: datetime | None, attempted_at: datetime) -> str:
    if state != "available":
        return "unavailable"
    if observed_at is None:
        return "unknown"
    if observed_at > attempted_at + timedelta(seconds=ATTEMPT_WINDOW_SECONDS):
        return "future"
    age = max(0.0, (attempted_at - observed_at).total_seconds())
    return "fresh" if age <= DEFAULT_TTL_SECONDS else "stale"


def _state_of(item: dict) -> str:
    raw = item.get("availability") or "unavailable"
    if raw in ("available", "unavailable", "reauth_required"):
        return raw
    return "unavailable"


def _account_key(item: dict) -> str:
    account_id = item.get("account_id")
    if isinstance(account_id, str) and account_id:
        return account_id
    return ""


def _error_for_reader(errors, reader: str) -> str | None:
    for entry in errors or []:
        if not isinstance(entry, dict):
            continue
        if _ERROR_ORIGIN_READER.get(entry.get("origin")) == reader and entry.get("error"):
            return entry.get("error")
    return None


def _window_rows(item: dict) -> list[tuple[str, dict]]:
    windows = item.get("windows") or {}
    return [(kind, raw) for kind in _WINDOW_KINDS if isinstance(raw := windows.get(kind), dict)]


def _account_signals(item: dict) -> tuple[str | None, bool | None]:
    plan = item.get("plan")
    if not isinstance(plan, str) or not plan:
        plan = None
    reached = item.get("limit_reached")
    if not isinstance(reached, bool):
        reached = None
    return plan, reached


def _account_observation(attempt_id: str, user_id: int, item: dict) -> dict:
    plan, limit_reached = _account_signals(item)
    return {
        "attempt_id": attempt_id,
        "user_id": user_id,
        "provider": item.get("provider") or "",
        "reader": item.get("backend") or "",
        "account_key": _account_key(item),
        "account_name": item.get("account_name"),
        "state": _state_of(item),
        "error": item.get("error"),
        "observed_at": _parse_utc(item.get("observed_at")),
        "window_kind": None,
        "window_minutes": None,
        "used_percent": None,
        "reset_at": None,
        "plan": plan,
        "limit_reached": limit_reached,
    }


def build_rows(user_id: int, attempt_id: str, attempted_at: str, trigger: str,
               status: str, error: str | None, envelope: dict | None) -> tuple[dict, list[dict]]:
    """Pure: one attempt dict plus its observation dicts. No I/O."""
    collected = _parse_utc(attempted_at)
    if collected is None:
        raise ValueError(f"unparseable attempted_at: {attempted_at!r}")
    attempt = {
        "attempt_id": attempt_id,
        "user_id": user_id,
        "attempted_at": collected,
        "trigger": trigger,
        "error": error,
    }
    if not isinstance(envelope, dict):
        return attempt, []

    providers = [p for p in (envelope.get("providers") or []) if isinstance(p, dict)]
    errors = envelope.get("errors") or []
    observations: list[dict] = []
    seen_readers = set()

    for item in providers:
        reader = item.get("backend") or ""
        seen_readers.add(reader)
        account = _account_observation(attempt_id, user_id, item)
        observations.append(account)
        for window_kind, raw in _window_rows(item):
            observations.append({
                **account,
                "window_kind": window_kind,
                "window_minutes": _WINDOW_MINUTES.get(window_kind),
                "used_percent": _valid_percent(raw.get("used_percent")),
                "reset_at": _parse_utc(raw.get("reset_at")),
                "plan": None,
                "limit_reached": None,
            })

    if status == "ok":
        for reader in EXPECTED_READERS:
            if reader in seen_readers:
                continue
            observations.append({
                "attempt_id": attempt_id,
                "user_id": user_id,
                "provider": _READER_PROVIDER.get(reader, ""),
                "reader": reader,
                "account_key": "",
                "account_name": None,
                "state": "missing",
                "error": _error_for_reader(errors, reader),
                "observed_at": None,
                "window_kind": None,
                "window_minutes": None,
                "used_percent": None,
                "reset_at": None,
                "plan": None,
                "limit_reached": None,
            })
    return attempt, observations


def record_attempt(user_id: int, attempt_id: str, attempted_at: str, trigger: str,
                   status: str, error: str | None = None, envelope: dict | None = None) -> bool:
    """Persist one attempt. Returns False when attempt_id was already stored."""
    attempt, observations = build_rows(
        user_id, attempt_id, attempted_at, trigger, status, error, envelope,
    )
    return repo.insert_attempt(attempt, observations)


# --- Live snapshot derived from the latest successful attempt --------------

def latest_snapshot(user_id: int) -> dict | None:
    """The Live provider envelope derived from the newest attempts.

    Providers come from the newest *successful* attempt; `last_attempt_*`
    describe the newest attempt of either kind. Returns None before any
    attempt has been recorded.
    """
    from storage.database.base import get_db
    from storage.entity.subscription_limit_attempt import SubscriptionLimitAttemptEntity
    from storage.entity.subscription_limit_observation import SubscriptionLimitObservationEntity

    with get_db() as session:
        attempts = (
            session.query(SubscriptionLimitAttemptEntity)
            .filter(SubscriptionLimitAttemptEntity.user_id == user_id)
            .order_by(
                SubscriptionLimitAttemptEntity.attempted_at.desc(),
                SubscriptionLimitAttemptEntity.attempt_id.desc(),
            )
            .limit(1)
            .all()
        )
        latest = attempts[0] if attempts else None
        if latest is None:
            return None
        success = (
            session.query(SubscriptionLimitAttemptEntity)
            .filter(
                SubscriptionLimitAttemptEntity.user_id == user_id,
                SubscriptionLimitAttemptEntity.error.is_(None),
            )
            .order_by(
                SubscriptionLimitAttemptEntity.attempted_at.desc(),
                SubscriptionLimitAttemptEntity.attempt_id.desc(),
            )
            .limit(1)
            .first()
        )
        observations = []
        if success is not None:
            observations = (
                session.query(SubscriptionLimitObservationEntity)
                .filter(SubscriptionLimitObservationEntity.attempt_id == success.attempt_id)
                .all()
            )
        session.expunge_all()

    providers = _providers_from_observations(observations)
    return {
        "providers": providers,
        "errors": [],
        "last_attempt_at": _iso(latest.attempted_at),
        "last_success_at": _iso(success.attempted_at) if success is not None else None,
        "last_attempt_status": "ok" if latest.error is None else "failed",
        "last_attempt_error": latest.error,
    }


def _providers_from_observations(observations) -> list[dict]:
    """Fold account + window observation rows into normalized provider items."""
    accounts: dict[tuple, dict] = {}
    windows: dict[tuple, dict] = {}
    for row in observations:
        key = (row.provider, row.reader, row.account_key)
        if row.window_kind is None:
            accounts[key] = row
        else:
            windows.setdefault(key, {})[row.window_kind] = row

    out = []
    for key in sorted(accounts, key=lambda k: (k[1], k[2], k[0])):
        account = accounts[key]
        item = {
            "backend": account.reader,
            "provider": account.provider,
            "account_id": account.account_key or None,
            "account_name": account.account_name,
            "observed_at": _iso(account.observed_at),
            "source": account.reader,
            "availability": account.state,
            "freshness": "unavailable",
            "error": account.error,
            "windows": {},
        }
        if account.plan is not None:
            item["plan"] = account.plan
        if account.limit_reached is not None:
            item["limit_reached"] = account.limit_reached
        for kind, window in windows.get(key, {}).items():
            used = window.used_percent
            item["windows"][kind] = {
                "used_percent": used,
                "remaining_percent": _remaining_percent(used),
                "reset_at": _iso(window.reset_at),
            }
        out.append(item)
    return out


def with_read_freshness(providers: list[dict]) -> list[dict]:
    """Recompute freshness at read time against READ_FRESH_SECONDS."""
    return [
        {**item, "freshness": _snapshot_freshness(
            item.get("availability") or "unavailable",
            item.get("observed_at"),
            item.get("windows") or {},
            READ_FRESH_SECONDS,
        )}
        for item in providers
    ]


def latest_provider_observation(user_id: int, reader: str, *,
                                provider: str | None = None,
                                account_key: str | None = None) -> dict | None:
    """The newest account-level observation for one reader, with its windows.

    Reads observations from any attempt (successful or failed) because the
    server-side OpenCode Go read persists its observations even when the VM
    read fails. Ordering follows the attempt stamp so a later failed VM attempt
    still carries the newest OpenCode meter reading. `provider` and
    `account_key` narrow the read to one route provider and one account
    fingerprint, so multiple keys or per-bot accounts never cross-read.
    """
    from storage.database.base import get_db
    from storage.entity.subscription_limit_attempt import SubscriptionLimitAttemptEntity
    from storage.entity.subscription_limit_observation import SubscriptionLimitObservationEntity

    with get_db() as session:
        query = (
            session.query(SubscriptionLimitObservationEntity)
            .join(
                SubscriptionLimitAttemptEntity,
                SubscriptionLimitAttemptEntity.attempt_id
                == SubscriptionLimitObservationEntity.attempt_id,
            )
            .filter(
                SubscriptionLimitObservationEntity.user_id == user_id,
                SubscriptionLimitObservationEntity.reader == reader,
                SubscriptionLimitObservationEntity.window_kind.is_(None),
            )
        )
        if provider is not None:
            query = query.filter(
                SubscriptionLimitObservationEntity.provider == provider,
            )
        if account_key is not None:
            query = query.filter(
                SubscriptionLimitObservationEntity.account_key == account_key,
            )
        account = (
            query.order_by(
                SubscriptionLimitAttemptEntity.attempted_at.desc(),
                SubscriptionLimitAttemptEntity.attempt_id.desc(),
                SubscriptionLimitObservationEntity.id.desc(),
            )
            .first()
        )
        if account is None:
            return None
        result = _observation_dict(session, user_id, account)
        session.expunge_all()
    return result


def latest_observed_provider(user_id: int, reader: str, *,
                             provider: str | None = None) -> dict | None:
    """The newest observed account-level observation for one reader.

    Reads observations from any attempt and orders by the source `observed_at`
    first (null last), then attempt stamp and row id, so a newer meter reading
    wins deterministically even when it arrived on a later failed attempt.
    """
    from storage.database.base import get_db
    from storage.entity.subscription_limit_attempt import SubscriptionLimitAttemptEntity
    from storage.entity.subscription_limit_observation import SubscriptionLimitObservationEntity

    with get_db() as session:
        query = (
            session.query(SubscriptionLimitObservationEntity)
            .join(
                SubscriptionLimitAttemptEntity,
                SubscriptionLimitAttemptEntity.attempt_id
                == SubscriptionLimitObservationEntity.attempt_id,
            )
            .filter(
                SubscriptionLimitObservationEntity.user_id == user_id,
                SubscriptionLimitObservationEntity.reader == reader,
                SubscriptionLimitObservationEntity.window_kind.is_(None),
            )
        )
        if provider is not None:
            query = query.filter(
                SubscriptionLimitObservationEntity.provider == provider,
            )
        account = (
            query.order_by(
                SubscriptionLimitObservationEntity.observed_at.desc().nullslast(),
                SubscriptionLimitAttemptEntity.attempted_at.desc(),
                SubscriptionLimitAttemptEntity.attempt_id.desc(),
                SubscriptionLimitObservationEntity.id.desc(),
            )
            .first()
        )
        if account is None:
            return None
        result = _observation_dict(session, user_id, account)
        session.expunge_all()
    return result


def _observation_dict(session, user_id: int, account) -> dict:
    from storage.entity.subscription_limit_observation import SubscriptionLimitObservationEntity

    windows = (
        session.query(SubscriptionLimitObservationEntity)
        .filter(
            SubscriptionLimitObservationEntity.attempt_id == account.attempt_id,
            SubscriptionLimitObservationEntity.user_id == user_id,
            SubscriptionLimitObservationEntity.provider == account.provider,
            SubscriptionLimitObservationEntity.reader == account.reader,
            SubscriptionLimitObservationEntity.account_key == account.account_key,
            SubscriptionLimitObservationEntity.window_kind.isnot(None),
        )
        .all()
    )
    return {
        "provider": account.provider,
        "reader": account.reader,
        "account_key": account.account_key,
        "account_name": account.account_name,
        "state": account.state,
        "error": account.error,
        "observed_at": _iso(account.observed_at),
        "plan": account.plan,
        "limit_reached": account.limit_reached,
        "windows": {
            row.window_kind: {
                "used_percent": row.used_percent,
                "remaining_percent": _remaining_percent(row.used_percent),
                "reset_at": _iso(row.reset_at),
            }
            for row in windows if row.window_kind
        },
    }


# --- bounded history read ---------------------------------------------------

def _parse_range(from_date: str, to_date: str) -> tuple[date, date]:
    try:
        start = date.fromisoformat(from_date)
        end = date.fromisoformat(to_date)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid limit history date range") from exc
    if end < start:
        raise ValueError("to_date must be on or after from_date")
    if (end - start).days + 1 > MAX_RANGE_DAYS:
        raise RangeTooLarge()
    return start, end


def _range_bounds(start: date, end: date) -> tuple[datetime, datetime]:
    tz = _time_filter_tz()
    lo = datetime.combine(start, time.min, tzinfo=tz).astimezone(timezone.utc)
    hi = datetime.combine(end + timedelta(days=1), time.min, tzinfo=tz).astimezone(timezone.utc)
    return lo, hi


def _attempted_at_dt(attempt) -> datetime:
    parsed = _parse_utc(attempt.attempted_at)
    return parsed or datetime.now(timezone.utc)


def _entry_from(samples_in: list[dict]) -> dict:
    """One (backend, account, window, reset group) entry from its samples."""
    latest = max(samples_in, key=lambda s: (s["attempted_at"], s["attempt_id"]))
    distinct = {s["observed_at"] for s in samples_in}
    max_used = None
    for sample in samples_in:
        used = sample["used_percent"]
        if used is not None and (max_used is None or used > max_used):
            max_used = used
    return {
        "backend": latest["backend"],
        "provider": latest["provider"],
        "account_key": latest["account_key"],
        "account_name": latest["account_name"],
        "window_key": latest["window_key"],
        "reset_at": _iso(latest["reset_at"]),
        "used_percent": latest["used_percent"],
        "remaining_percent": _remaining_percent(latest["used_percent"]),
        "observed_at": _iso(latest["observed_at"]),
        "freshness": _freshness(latest["state"], latest["observed_at"], latest["attempted_at"]),
        "state": latest["state"],
        "error": latest["error"],
        "plan": latest["plan"],
        "limit_reached": latest["limit_reached"],
        "extra": None,
        "source": latest["source"],
        "max_used_percent": max_used,
        "distinct_observations": len(distinct),
        "samples": len(samples_in),
    }


def _hours_in_range(start: date, end: date, now: datetime) -> list[tuple[date, int]]:
    local_now = now.astimezone(_time_filter_tz())
    hours = []
    day = start
    while day <= end:
        last = 23
        if day == local_now.date():
            last = local_now.hour
        elif day > local_now.date():
            break
        for hour in range(last + 1):
            hours.append((day, hour))
        day += timedelta(days=1)
    return hours


_USAGE_PROVIDER = {"anthropic": "anthropic", "openai": "openai", "xai": "x-ai"}


def _usage_for(user_id: int, start: date, end: date) -> list[dict]:
    """Per (date, hour, provider) sums from the usage window."""
    from_date = start.isoformat()
    to_date = end.isoformat()
    count = window_service.count_for(user_id, "hour", from_date=from_date, to_date=to_date)
    rows = window_service.list_for(
        user_id, grain="hour", from_date=from_date, to_date=to_date, limit=count + 1,
    )
    if len(rows) > count:
        raise RangeTooLarge()
    grouped: dict[tuple, dict] = {}
    for row in rows:
        provider = _USAGE_PROVIDER.get(row.model_vendor, row.model_vendor)
        key = (row.usage_date, row.usage_hour, provider)
        bucket = grouped.setdefault(key, {
            "usage_date": row.usage_date,
            "usage_hour": row.usage_hour,
            "provider": provider,
            "all_tokens": 0,
            "requests": 0,
            "cost": 0.0,
            "cost_basis": [],
        })
        bucket["all_tokens"] += row.all_tokens or 0
        bucket["requests"] += row.requests or 0
        bucket["cost"] += row.cost or 0.0
        if row.cost_basis and row.cost_basis not in bucket["cost_basis"]:
            bucket["cost_basis"].append(row.cost_basis)
    out = []
    for bucket in grouped.values():
        bases = bucket.pop("cost_basis")
        bucket["cost_basis"] = bases[0] if len(bases) == 1 else (bases or None)
        out.append(bucket)
    out.sort(key=lambda b: (b["usage_date"], b["usage_hour"], b["provider"]))
    return out


def _samples_for_attempt(attempt, observations) -> list[dict]:
    """Unified account / window samples for one attempt."""
    attempted_at = _attempted_at_dt(attempt)
    accounts: dict[tuple, dict] = {}
    window_rows: dict[tuple, list] = {}
    for row in observations:
        key = (row.provider or "", row.reader or "", row.account_key or "")
        if row.window_kind is None:
            accounts[key] = row
        else:
            window_rows.setdefault(key, []).append(row)

    samples = []
    for key, account in accounts.items():
        base = {
            "backend": account.reader,
            "provider": account.provider,
            "account_key": account.account_key,
            "account_name": account.account_name,
            "state": account.state,
            "error": account.error,
            "observed_at": account.observed_at,
            "plan": account.plan,
            "limit_reached": account.limit_reached,
            "source": account.reader,
            "attempted_at": attempted_at,
            "attempt_id": attempt.attempt_id,
        }
        rows = window_rows.get(key) or []
        if not rows:
            samples.append({**base, "window_key": "", "used_percent": None, "reset_at": None})
            continue
        for row in rows:
            samples.append({
                **base,
                "window_key": row.window_kind,
                "used_percent": row.used_percent,
                "reset_at": row.reset_at,
            })
    return samples


def list_limit_history(user_id: int, from_date: str, to_date: str,
                       backend: str | None = None, now: datetime | None = None) -> dict:
    """Bounded, complete read. Raises ValueError for a bad range and
    RangeTooLarge when the window is too wide or holds too many rows."""
    start, end = _parse_range(from_date, to_date)
    lo, hi = _range_bounds(start, end)
    if repo.count_observations(user_id, lo, hi) > MAX_OBSERVATIONS:
        raise RangeTooLarge()
    if repo.count_attempts(user_id, lo, hi) > MAX_ATTEMPTS:
        raise RangeTooLarge()

    attempts = repo.list_attempts(user_id, lo, hi)
    observations = repo.list_observations(user_id, lo, hi)
    if backend:
        observations = [row for row in observations if row.reader == backend]

    by_attempt: dict[str, list] = {}
    for row in observations:
        by_attempt.setdefault(row.attempt_id, []).append(row)

    hours: dict[tuple, dict] = {}
    for attempt in attempts:
        attempted_at = _attempted_at_dt(attempt)
        local = attempted_at.astimezone(_time_filter_tz())
        key = (local.date().isoformat(), local.hour)
        hour = hours.setdefault(key, {
            "date": key[0],
            "hour": key[1],
            "attempts": 0,
            "ok": 0,
            "failed": 0,
            "failed_errors": [],
            "entries": [],
            "_groups": {},
        })
        hour["attempts"] += 1
        if attempt.error is not None:
            hour["failed"] += 1
            if attempt.error not in hour["failed_errors"]:
                hour["failed_errors"].append(attempt.error)
        else:
            hour["ok"] += 1
        for sample in _samples_for_attempt(attempt, by_attempt.get(attempt.attempt_id, [])):
            group_key = (sample["backend"], sample["account_key"], sample["window_key"],
                         _iso(sample["reset_at"]))
            hour["_groups"].setdefault(group_key, []).append(sample)

    now = now or datetime.now(timezone.utc)
    out_hours = []
    for day, hour_num in _hours_in_range(start, end, now):
        slot = hours.get((day.isoformat(), hour_num))
        if slot is None:
            out_hours.append({
                "date": day.isoformat(),
                "hour": hour_num,
                "attempts": 0,
                "ok": 0,
                "failed": 0,
                "failed_errors": [],
                "entries": [],
            })
            continue
        entries = [_entry_from(group) for group in slot.pop("_groups").values()]
        entries.sort(key=lambda e: (e["backend"], e["account_key"], e["window_key"], e["reset_at"] or ""))
        slot["entries"] = entries
        out_hours.append(slot)

    return {
        "timezone": os.getenv("Y_AGENT_TIMEZONE") or "Asia/Shanghai",
        "from_date": start.isoformat(),
        "to_date": end.isoformat(),
        "complete": True,
        "hours": out_hours,
        "usage": _usage_for(user_id, start, end),
    }
