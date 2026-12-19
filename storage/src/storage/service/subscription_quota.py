"""Shared subscription quota health gate for provider route selection (todo 4893).

OpenCode Go meters one subscription account through its usage endpoint. The
worker persists each read as `subscription_limit_observation` rows (reader
`opencode`); this module is the single owner of the health thresholds and of
the route-key fingerprint match. The launch path asks whether the bot's
`opencode` route is healthy and excludes it from the hashed route draw when it
is not, so an exhausted or unknown meter falls back to the bot's paid route
instead of failing the chat.

Healthy means: the newest observation for the user/reader is `available`, is
not `limit_reached`, was observed at most 60 minutes ago, carries all three
OpenCode windows (`five_hour`, `one_week`, `monthly`) with every used
percentage below 90, and its account fingerprint matches the bot route's key.
Anything else is unhealthy, failing closed to the paid route.
"""

import hashlib
import math
from datetime import datetime, timezone

from storage.dto.bot import stored_routes_of
from storage.service import model_usage_limit_history as limit_history

OPENCODE_PROVIDER = "opencode"
OPENCODE_READER = "opencode"

HEALTH_MAX_AGE_SECONDS = 60 * 60
HEALTH_MAX_USED_PERCENT = 90.0
HEALTH_REQUIRED_WINDOWS = ("five_hour", "one_week", "monthly")

_FINGERPRINT_LENGTH = 12


def key_fingerprint(api_key: str) -> str:
    """A short, non-secret account fingerprint for one provider API key."""
    key = (api_key or "").strip()
    if not key:
        return ""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:_FINGERPRINT_LENGTH]


def _parse_utc(value) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _used_percent(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    used = float(value)
    return used if math.isfinite(used) else None


def opencode_meter_healthy(user_id: int, api_key: str, *,
                           now: datetime | None = None) -> bool:
    """Whether the newest OpenCode Go meter observation allows the opencode route."""
    latest = limit_history.latest_provider_observation(user_id, OPENCODE_READER)
    if not isinstance(latest, dict):
        return False
    if latest.get("state") != "available":
        return False
    if latest.get("limit_reached") is True:
        return False
    observed_at = _parse_utc(latest.get("observed_at"))
    if observed_at is None:
        return False
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    if (current - observed_at).total_seconds() > HEALTH_MAX_AGE_SECONDS:
        return False
    if not api_key or latest.get("account_key") != key_fingerprint(api_key):
        return False
    windows = latest.get("windows") or {}
    for kind in HEALTH_REQUIRED_WINDOWS:
        window = windows.get(kind)
        if not isinstance(window, dict):
            return False
        used = _used_percent(window.get("used_percent"))
        if used is None or used >= HEALTH_MAX_USED_PERCENT:
            return False
    return True


def _opencode_route(config):
    routes = stored_routes_of(config) or []
    return next((item for item in routes if item.get("provider") == OPENCODE_PROVIDER), None)


def opencode_route_healthy(user_id: int, config, *,
                           now: datetime | None = None) -> bool:
    """Whether `config` has an `opencode` route whose meter is healthy.

    A bot without a valid `opencode` route is never healthy for subscription
    routing (the todo auto-tagging rule requires the target policy bot to
    actually carry the subscription route).
    """
    route = _opencode_route(config)
    if route is None:
        return False
    return opencode_meter_healthy(user_id, route.get("api_key") or "", now=now)


def excluded_providers_for_bot(user_id: int, config, *,
                               now: datetime | None = None) -> set[str]:
    """Provider routes the quota gate must keep out of this launch's route draw.

    A bot with no valid `opencode` route has nothing to gate. When the latest
    meter observation is healthy the set is empty and normal hashing applies;
    an unhealthy or absent observation excludes `opencode` so the paid route
    takes over.
    """
    route = _opencode_route(config)
    if route is None:
        return set()
    if opencode_meter_healthy(user_id, route.get("api_key") or "", now=now):
        return set()
    return {OPENCODE_PROVIDER}
