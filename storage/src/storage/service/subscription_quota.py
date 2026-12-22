"""Shared subscription quota health gate for provider route selection (todo 4893).

A subscription-backed route provider (`opencode`, `vercel`) meters one
subscription account through its usage endpoint. The worker persists each read
as `subscription_limit_observation` rows (keyed by reader and account
fingerprint); this module is the single owner of the provider registry, the
per-provider required windows, the health thresholds and the route-key
fingerprint match. Subscription routes are recognized by route provider, never
by bot name: any policy bot (`default`, `fast`, `slow`) may carry zero, one or
several subscription routes alongside paid routes.

Each route's account is judged from the newest persisted observation for that
route's provider and key fingerprint, so multiple keys or per-bot accounts never
read each other's state. Healthy means: the newest observation is `available`,
is not `limit_reached`, was observed at most 60 minutes ago, carries every
window its provider requires (`five_hour`, `one_week` and `monthly` for
OpenCode Go; `monthly` only for Vercel Token Pass) with every used percentage
below 90, and its account fingerprint matches the route key. Anything else is
unhealthy, failing closed to the bot's paid route or row connection.
"""

import hashlib
import math
from datetime import datetime, timezone

from loguru import logger

from storage.dto.bot import stored_routes_of
from storage.service import model_usage_limit_history as limit_history

OPENCODE_PROVIDER = "opencode"
OPENCODE_READER = "opencode"
VERCEL_PROVIDER = "vercel"
VERCEL_READER = "vercel"

# Route provider -> persisted observation reader. Extending subscription
# support is registering one entry here plus its probe/observation writer.
SUBSCRIPTION_READERS = {
    OPENCODE_PROVIDER: OPENCODE_READER,
    VERCEL_PROVIDER: VERCEL_READER,
}
SUBSCRIPTION_PROVIDERS = frozenset(SUBSCRIPTION_READERS)

# Route provider -> the meter windows that provider must carry. OpenCode Go
# meters three windows; Vercel Token Pass reports only the monthly allowance
# (`window` is null on Token Pass Plus), so requiring five_hour/one_week there
# would reject every Vercel observation.
SUBSCRIPTION_REQUIRED_WINDOWS = {
    OPENCODE_PROVIDER: ("five_hour", "one_week", "monthly"),
    VERCEL_PROVIDER: ("monthly",),
}

HEALTH_MAX_AGE_SECONDS = 60 * 60
HEALTH_MAX_USED_PERCENT = 90.0

_FINGERPRINT_LENGTH = 12


def key_fingerprint(api_key: str) -> str:
    """A short, non-secret account fingerprint for one provider API key."""
    key = (api_key or "").strip()
    if not key:
        return ""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:_FINGERPRINT_LENGTH]


def _subscription_provider(provider) -> str | None:
    """The normalized subscription route provider name, or None."""
    name = provider.strip().lower() if isinstance(provider, str) else ""
    return name if name in SUBSCRIPTION_PROVIDERS else None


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


def provider_meter_healthy(user_id: int, provider: str, api_key: str, *,
                           now: datetime | None = None) -> bool:
    """Whether the newest observation for this provider/key account is healthy."""
    name = _subscription_provider(provider)
    fingerprint = key_fingerprint(api_key)
    if name is None or not fingerprint:
        return False
    latest = limit_history.latest_provider_observation(
        user_id, SUBSCRIPTION_READERS[name], provider=name, account_key=fingerprint,
    )
    if not isinstance(latest, dict):
        return False
    if latest.get("state") != "available":
        return False
    if latest.get("provider") != name:
        return False
    if latest.get("limit_reached") is True:
        return False
    if latest.get("account_key") != fingerprint:
        return False
    observed_at = _parse_utc(latest.get("observed_at"))
    if observed_at is None:
        return False
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    if (current - observed_at).total_seconds() > HEALTH_MAX_AGE_SECONDS:
        return False
    windows = latest.get("windows") or {}
    for kind in SUBSCRIPTION_REQUIRED_WINDOWS[name]:
        window = windows.get(kind)
        if not isinstance(window, dict):
            return False
        used = _used_percent(window.get("used_percent"))
        if used is None or used >= HEALTH_MAX_USED_PERCENT:
            return False
    return True


def subscription_routes(config) -> list[dict]:
    """Stored routes of `config` whose provider is backed by a subscription meter."""
    routes = stored_routes_of(config) or []
    return [
        item for item in routes
        if _subscription_provider(item.get("provider")) is not None
    ]


def subscription_providers_of(config) -> set[str]:
    """The subscription provider names carried by `config`'s stored routes."""
    return {
        _subscription_provider(item.get("provider"))
        for item in subscription_routes(config)
        if _subscription_provider(item.get("provider")) is not None
    }


def _route_weight(route: dict) -> float:
    weight = route.get("weight")
    if isinstance(weight, bool) or not isinstance(weight, (int, float)):
        return 0.0
    return float(weight)


def subscription_route_healthy(user_id: int, route: dict, *,
                               now: datetime | None = None) -> bool:
    """Whether one stored subscription route's account meter is healthy."""
    provider = _subscription_provider(route.get("provider"))
    if provider is None:
        return False
    return provider_meter_healthy(
        user_id, provider, route.get("api_key") or "", now=now,
    )


def has_healthy_subscription_route(user_id: int, config, *,
                                   require_positive: bool = True,
                                   now: datetime | None = None) -> bool:
    """Whether `config` has a healthy subscription route.

    With `require_positive` (the auto-tagging default) a zero-weight
    failover-only subscription route does not count: the target policy bot
    must actually route traffic to the subscription when healthy. A bot with
    no valid subscription route is never healthy for this check.
    """
    for route in subscription_routes(config):
        if require_positive and _route_weight(route) <= 0:
            continue
        if subscription_route_healthy(user_id, route, now=now):
            return True
    return False


def excluded_providers_for_bot(user_id: int, config, *,
                               now: datetime | None = None) -> set[str]:
    """Provider routes the quota gate must keep out of this launch's route draw.

    A bot with no valid subscription route has nothing to gate. Every unhealthy
    subscription route excludes its provider so the bot's paid routes take
    over; an observation read failure fails closed for that provider.
    """
    excluded = set()
    for route in subscription_routes(config):
        provider = _subscription_provider(route.get("provider"))
        if provider is None:
            continue
        try:
            healthy = subscription_route_healthy(user_id, route, now=now)
        except Exception as exc:
            logger.warning(
                "subscription meter check failed for provider {}: {}; failing closed",
                provider, type(exc).__name__,
            )
            healthy = False
        if not healthy:
            excluded.add(provider)
    return excluded
