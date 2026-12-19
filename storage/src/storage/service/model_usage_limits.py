"""Normalization and the derived latest snapshot for live subscription
limit-window status (Codex 5h + 1w windows, Grok billing-period window).
Claude subscription rows are not read or served (todo 4138).

Separate operational dataset from the usage window tables. Refreshes are
stored in `subscription_limit_attempt` / `subscription_limit_observation`
(todo 3717, `storage.service.model_usage_limit_history`): one attempt row per
refresh plus one account-level observation and one row per `window_kind`. The
latest snapshot is derived here from the newest successful attempt, so
ordinary `GET /api/usage/limits` reads (`agent.usage_limits.get_limit_status`,
`refresh=False`) are plain DB reads and never touch the VM/SSH/CLI path. No
`user_preference` row is written. The live provider read itself still happens
in the `y` CLI on the user's VM and is still SSH'd into from the `agent`
package (which needs `agent.config` / `agent.vm_command`, and `storage` must
not depend on `agent`, the reverse of the existing dependency direction) — but
only from `agent.usage_limits.refresh_and_persist_snapshot`, called by the
30-minute worker sweep and by the explicit `?refresh=true` retry, not from
every poll. This module normalizes the CLI's raw per-provider readings into a
stable contract, computes derived fields (remaining percent, freshness),
selects one best account row per backend for the Usage cards, and owns the
derived snapshot read plus the normalization helpers the history writer uses.
"""

import math
from datetime import datetime, timezone

from loguru import logger

# TTL passed to normalize_envelope for a single live CLI attempt (todo 3226:
# still used at refresh time; no longer used to gate an ordinary read, see
# READ_FRESH_SECONDS).
DEFAULT_TTL_SECONDS = 300

# Claude subscription limits are no longer collected. Rows and errors from
# that path are dropped at normalize, merge, and read. Nothing rewrites the
# stored attempt history just to delete them (todo 4138).
_DROPPED_BACKEND = "claude_code"
_DROPPED_ERROR_ORIGINS = frozenset({"claude_code", "anthropic"})

_WINDOW_KINDS = ("five_hour", "one_week", "billing_period", "monthly")

# Providers kept out of the Live Usage cards. OpenCode Go is read for route
# health and limit history only (todo 4893); Vercel AI Gateway feeds the
# Provider tab only (todo 4906); their rows stay in history tables.
_NON_LIVE_BACKENDS = frozenset({"opencode", "vercel"})

# Backends whose newest persisted observation is merged into the all-backend
# snapshot used by the module host (todo 4906).
_OBSERVATION_BACKENDS = ("opencode", "vercel")

# --- persisted snapshot (todo 3226, derived in todo 4570) -----------------
#
# Ordinary `GET /api/usage/limits` reads no longer run the CLI: a 30-minute
# worker sweep (agent.usage_limits.refresh_and_persist_snapshot) is the only
# writer, leaving one durable attempt (plus observations) per refresh. Reads
# derive the latest successful attempt and recompute freshness from each
# provider's own observed_at, never restamping it and never touching
# VM/SSH/CLI.

# Fresh classification window for a *read* of the derived snapshot.
# Narrower than the 30-minute refresh cadence (todo 3564): a successful
# snapshot reads `fresh` for 10 minutes after each refresh and `stale` for
# the other 20, and `observed_at` is never restamped. Age stays truthful
# rather than stretching "fresh" across the whole idle-preserving interval.
READ_FRESH_SECONDS = 600

# Startup / never-refreshed state: no successful snapshot exists yet.
_SNAPSHOT_UNAVAILABLE = "snapshot_unavailable"

# The whole closed error vocabulary, in one place, for callers that have to
# validate a code coming back out of a snapshot before putting it somewhere
# bounded (the worker sweep's per-user log line). Anything outside this set is
# not a code this system produces and must be collapsed by the caller rather
# than forwarded. See docs/prd/bot-usage.md "Error vocabulary is a closed set
# of codes".
ERROR_CODES = frozenset({
    # provider-level, produced by the VM CLI
    "not_logged_in", "reauth_required", "parse_failed", "transport_error",
    # transport-level, produced by agent.usage_limits
    "vm_unreachable", "cli_failed", "bad_payload", "no_usage_vm",
    # envelope-level, produced by normalize_envelope
    "malformed_item",
    # snapshot-level, produced here
    _SNAPSHOT_UNAVAILABLE,
})


# --- normalization --------------------------------------------------------

def _valid_percent(value) -> float | None:
    """Coerce to a finite float, or None for anything malformed (missing,
    non-numeric, bool, NaN, +/-Infinity) — malformed input must never
    masquerade as a real 0-100 percent. Booleans are rejected even though
    they are numeric in Python (`float(False) == 0.0`), so a JSON `false`
    cannot become a genuine zero. Numeric strings remain accepted."""
    if value is None or isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _remaining_percent(used_percent: float | None) -> float | None:
    """100 - used, clamped to [0, 100]; None in means None out."""
    if used_percent is None:
        return None
    return max(0.0, min(100.0, 100.0 - used_percent))


def _normalize_window(raw: dict | None) -> dict | None:
    if not raw:
        return None
    used = _valid_percent(raw.get("used_percent"))
    window = {
        "used_percent": used,
        "remaining_percent": _remaining_percent(used),
        "reset_at": raw.get("reset_at"),
    }
    if "extra" in raw:
        window["extra"] = raw["extra"]
    return window


def _age_seconds(observed_at: str) -> float | None:
    try:
        dt = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - dt).total_seconds()


def _has_required_window(windows: dict) -> bool:
    """True if any window kind carries a real percentage — not just
    five_hour/one_week, so a Grok-only billing_period row is usable rather
    than permanently `unavailable`."""
    return any(
        window is not None and window.get("used_percent") is not None
        for window in windows.values()
    )


def _freshness(availability: str, observed_at: str | None, windows: dict, ttl_seconds: int) -> str:
    """fresh / stale / unavailable, derived from source observed_at, required-
    window presence, and the freshness TTL — never from wall-clock page-load
    time and never assumed from a merely-successful provider read. Any
    non-"available" availability (unavailable, reauth_required, ...) is
    unavailable freshness."""
    if availability != "available":
        return "unavailable"
    if not observed_at or not _has_required_window(windows):
        return "unavailable"
    age = _age_seconds(observed_at)
    if age is None:
        return "unavailable"
    return "fresh" if age <= ttl_seconds else "stale"


def _dropped_provider(item) -> bool:
    return isinstance(item, dict) and item.get("backend") == _DROPPED_BACKEND


def _dropped_error(entry) -> bool:
    if not isinstance(entry, dict):
        return False
    origin = entry.get("origin")
    if not isinstance(origin, str):
        return False
    # Prefix covers the removed scrape reader's origin without keeping that
    # name as a live reference.
    return origin in _DROPPED_ERROR_ORIGINS or origin.startswith("claude_")


def _normalize_account(item: dict, ttl_seconds: int) -> dict:
    windows_raw = item.get("windows") or {}
    windows = {kind: _normalize_window(windows_raw.get(kind)) for kind in _WINDOW_KINDS}
    observed_at = item.get("observed_at")
    availability = item.get("availability") or "unavailable"
    account = {
        "backend": item.get("backend"),
        "provider": item.get("provider"),
        "account_id": item.get("account_id"),
        "account_name": item.get("account_name"),
        "observed_at": observed_at,
        "source": item.get("source"),
        "availability": availability,
        "freshness": _freshness(availability, observed_at, windows, ttl_seconds),
        "error": item.get("error"),
        "windows": windows,
    }
    # Account-wide, and only when the source actually sent them. Kept off the
    # row otherwise so an older payload shape stays byte-for-byte unchanged.
    plan = item.get("plan")
    if isinstance(plan, str) and plan:
        account["plan"] = plan
    if isinstance(item.get("limit_reached"), bool):
        account["limit_reached"] = item["limit_reached"]
    return account


def _observed_timestamp(observed_at: str | None) -> float:
    """A deterministic observation-recency value for candidate selection."""
    try:
        observed = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        return float("-inf")
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=timezone.utc)
    return observed.timestamp()


def _candidate_rank(account: dict, origin: str) -> tuple:
    """Rank one backend's candidates without depending on read order.

    A fresh usable snapshot always wins; an older usable snapshot is still
    more useful than an unavailable one. Stable lexical fields make exact
    ties deterministic when two candidates report the same observation.
    """
    freshness_rank = {"fresh": 2, "stale": 1, "unavailable": 0}.get(
        account.get("freshness"), 0
    )
    return (
        freshness_rank,
        _has_required_window(account.get("windows") or {}),
        account.get("availability") == "available",
        _observed_timestamp(account.get("observed_at")),
        tuple(
            tuple(-ord(character) for character in str(value or ""))
            for value in (
                account.get("account_id"),
                account.get("account_name"),
                account.get("provider"),
                account.get("source"),
                origin,
            )
        ),
    )


def normalize_envelope(raw: dict, ttl_seconds: int | None = None, origin: str = "vm") -> dict:
    """Normalize + rank a raw `{"providers": [...], "errors": [...]}` payload
    (the shape `y usage limits --json` emits) into the API envelope. One
    malformed item is isolated into `errors` without discarding the rest.

    A well-formed-JSON-but-wrong-shape payload (missing the `providers` key
    entirely, e.g. a producer emitting `{"error": "not logged in"}` on a bad
    login, or not even a dict) is distinct from a genuinely empty envelope:
    it must surface as a partial-read error, not silently collapse into
    `{"providers": [], "errors": []}` — which the UI cannot tell apart from
    "no subscription accounts configured".

    `origin` identifies the transport this payload came over (the caller's
    concept, e.g. "vm" for the CLI-over-SSH path); storage has no opinion on
    it beyond echoing it into candidate tie-breaks and error entries."""
    ttl = DEFAULT_TTL_SECONDS if ttl_seconds is None else ttl_seconds
    if not isinstance(raw, dict) or "providers" not in raw:
        return {"providers": [], "errors": [{"origin": origin, "error": "bad_payload"}]}

    raw_providers = raw.get("providers") or []
    errors: list[dict] = [
        entry for entry in (raw.get("errors") or []) if not _dropped_error(entry)
    ]

    candidates: dict[str, dict] = {}
    for item in raw_providers:
        if _dropped_provider(item):
            continue
        try:
            account = _normalize_account(item, ttl)
        except Exception as e:
            logger.warning("normalize_envelope: malformed item from CLI: {}", e)
            errors.append({"origin": origin, "error": "malformed_item"})
            continue
        backend = account.get("backend") or ""
        current = candidates.get(backend)
        if current is None or _candidate_rank(account, origin) > _candidate_rank(current, origin):
            candidates[backend] = account

    return {
        "providers": [candidates[backend] for backend in sorted(candidates)],
        "errors": errors,
    }


# --- persisted snapshot derived from the latest successful attempt -------

def _empty_snapshot() -> dict:
    return {
        "providers": [],
        "errors": [],
        "last_attempt_at": None,
        "last_success_at": None,
        "last_attempt_status": None,
        "last_attempt_error": None,
    }


def read_snapshot(user_id: int) -> dict:
    """Ordinary `GET /api/usage/limits` read, derived from the durable attempt
    tables (todo 4570, dropping the old `usage_limits_latest` preference).

    Providers come from the newest successful attempt; `last_attempt_*` come
    from the newest attempt of either kind. Freshness is recomputed at read
    time from each row's own `observed_at`, never stored. A row whose provider
    failed transiently in the newest successful attempt reports that failure
    directly instead of being merged with an older snapshot. Returns a
    bounded `snapshot_unavailable` envelope before the first attempt.
    """
    from storage.service import model_usage_limit_history as history

    stored = history.latest_snapshot(user_id)
    if stored is None:
        snapshot = _empty_snapshot()
        snapshot["errors"] = [{"origin": "snapshot", "error": _SNAPSHOT_UNAVAILABLE}]
        return snapshot
    providers = [
        provider for provider in (stored.get("providers") or [])
        if provider.get("backend") not in _NON_LIVE_BACKENDS
    ]
    return {
        "providers": history.with_read_freshness(providers),
        "errors": stored.get("errors") or [],
        "last_attempt_at": stored.get("last_attempt_at"),
        "last_success_at": stored.get("last_success_at"),
        "last_attempt_status": stored.get("last_attempt_status"),
        "last_attempt_error": stored.get("last_attempt_error"),
    }


def _snapshot_item_from_observation(observation: dict | None) -> dict | None:
    """Normalize one `latest_observed_provider` row into a snapshot item."""
    if not isinstance(observation, dict):
        return None
    reader = observation.get("reader") or observation.get("backend") or ""
    item = {
        "backend": reader,
        "provider": observation.get("provider"),
        "account_id": observation.get("account_key") or None,
        "account_name": observation.get("account_name"),
        "observed_at": observation.get("observed_at"),
        "source": reader,
        "availability": observation.get("state") or "unavailable",
        "freshness": "unavailable",
        "error": observation.get("error"),
        "windows": observation.get("windows") or {},
    }
    plan = observation.get("plan")
    if isinstance(plan, str) and plan:
        item["plan"] = plan
    if isinstance(observation.get("limit_reached"), bool):
        item["limit_reached"] = observation["limit_reached"]
    return item


def _snapshot_item_rank(item: dict) -> tuple:
    """Deterministic rank: newest observed_at wins, then stable lexical fields."""
    return (
        _observed_timestamp(item.get("observed_at")),
        item.get("availability") == "available",
        _has_required_window(item.get("windows") or {}),
        tuple(
            tuple(-ord(character) for character in str(value or ""))
            for value in (
                item.get("account_id"),
                item.get("account_name"),
                item.get("provider"),
                item.get("source"),
            )
        ),
    )


def combine_all_backend_providers(
    providers: list[dict], observations: list[dict | None] | None = None
) -> list[dict]:
    """Merge snapshot providers with the newest server-side observations.

    One deterministic item per backend, preferring the newest `observed_at`,
    so a newer server-side read is not shadowed by an older successful VM
    snapshot (or vice versa).
    """
    candidates = [item for item in providers or [] if isinstance(item, dict)]
    for observation in observations or []:
        item = _snapshot_item_from_observation(observation)
        if item is not None:
            candidates.append(item)
    selected: dict[str, dict] = {}
    for item in candidates:
        backend = item.get("backend") or ""
        current = selected.get(backend)
        if current is None or _snapshot_item_rank(item) > _snapshot_item_rank(current):
            selected[backend] = item
    return [selected[backend] for backend in sorted(selected)]


def read_all_backends_snapshot(user_id: int) -> list[dict]:
    """Normalized snapshot items for every subscription backend.

    The VM readers come from the newest successful attempt; opencode and
    vercel come from their newest persisted observation in any attempt, so a
    sleeping VM does not hide their meters. Freshness is recomputed at read
    time and only one deterministic item per backend is returned.
    """
    from storage.service import model_usage_limit_history as history

    stored = history.latest_snapshot(user_id)
    providers = list((stored or {}).get("providers") or [])
    observations = [
        history.latest_observed_provider(user_id, backend, provider=backend)
        for backend in _OBSERVATION_BACKENDS
    ]
    return history.with_read_freshness(
        combine_all_backend_providers(providers, observations)
    )
