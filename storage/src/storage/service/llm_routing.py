"""In-process provider routing for one bot (todo 4727).

A bot may carry `bot_config.routes`: a list of upstream providers that serve
the same model over the same backend protocol. One chat is pinned to exactly
one route per turn, chosen deterministically from `chat_id` (no write on the
happy path); a retryable upstream failure pins the other route on
`chat.provider_route` and keeps it there for the chat's lifetime. Both
providers cache prompt prefixes implicitly, so a chat must not alternate
routes on its own. A zero-weight route is failover-only (todo 4893): it is
never drawn while a positive-weight route exists, and an all-zero pool picks
the deterministic first route. When the launch passes excluded providers (the
subscription quota gate found a subscription route's meter unhealthy), the
draw skips them and reports `source="quota"` so the worker persists the
paid-route pin; if no eligible route remains, it selects none and reports
`source="quota_row"` so the launch falls back to the bot's row-level connection
without selecting the unhealthy route.

This module is pure: no HTTP, no database. The worker applies the result to
a launch entry, and the ledger derives its `source` from the same resolver.
"""

import hashlib
import re
from dataclasses import dataclass
from typing import Callable, Iterable, List, Optional

from loguru import logger

from storage.dto.bot import provider_base_url, provider_pipe_of, stored_routes_of

BUCKETS = 1000

# Ingestion pipes whose route can carry image input to the model, extensible as
# providers are verified. Recognized by base URL/key, never by route label or
# bot name.
IMAGE_INPUT_PIPES = frozenset({"openrouter"})


@dataclass(frozen=True)
class ProviderRoute:
    provider: str
    base_url: str
    model: str
    api_key: str
    weight: float
    backends: tuple


@dataclass(frozen=True)
class ChatProvider:
    """Result of resolving one chat's route for one backend."""

    route: Optional[ProviderRoute]
    pinned: bool
    # `pin` (chat.provider_route won), `hash` (deterministic assignment),
    # `quota` (excluded unhealthy provider skipped; paid-route fallback),
    # `quota_row` (all eligible routes excluded; no route, use the bot row
    # connection), `image` (image-capable fallback selected for an image turn),
    # `image_unsupported` (no eligible image-capable route for an image turn),
    # `none` (no routes) or `unsupported` (routes exist, none serves backend).
    source: str


def routes_of(config) -> List[ProviderRoute]:
    """Valid stored routes, or an empty list. Malformed rows route nothing."""
    return [ProviderRoute(**item) for item in (stored_routes_of(config) or [])]


def eligible_routes(routes: List[ProviderRoute], backend: Optional[str]) -> List[ProviderRoute]:
    """Routes serving `backend`, ordered by provider name.

    Ordering makes the assignment independent of how the operator listed the
    routes, so reordering a bot's JSON never moves a live chat.
    """
    chosen = [route for route in routes if backend is None or backend in route.backends]
    return sorted(chosen, key=lambda route: route.provider)


def route_image_capable(route: ProviderRoute,
                        model_image_capable: Optional[Callable[[str], bool]] = None,
                        fallback_model: Optional[str] = None) -> bool:
    """Whether `route` can carry image input.

    Requires an image-input pipe (from the route base URL/key, never the route
    label) and a catalog model declaring image input. The route model stands,
    falling back to the bot model when the route carries none.
    """
    if provider_pipe_of(route.base_url, route.api_key) not in IMAGE_INPUT_PIPES:
        return False
    model = (route.model or "").strip() or (fallback_model or "").strip()
    if not model or model_image_capable is None:
        return False
    return bool(model_image_capable(model))


def _bucket(chat_id: str) -> int:
    digest = hashlib.sha256((chat_id or "").encode("utf-8")).hexdigest()
    return int(digest, 16) % BUCKETS


def pick_route(routes: List[ProviderRoute], chat_id: str,
               backend: Optional[str] = None) -> Optional[ProviderRoute]:
    """Deterministic weighted assignment of `chat_id` over the eligible routes.

    Weights are relative, so 40/60, 4/6 and 0.4/0.6 all give the same split.
    Zero-weight routes are failover-only: they are excluded from the draw while
    any positive-weight route exists. An all-zero pool picks the deterministic
    first route (provider-name order).
    """
    chosen = eligible_routes(routes, backend)
    if not chosen:
        return None
    positive = [route for route in chosen if route.weight > 0]
    if not positive:
        return chosen[0]
    total = sum(route.weight for route in positive)
    bucket = _bucket(chat_id)
    cumulative = 0.0
    for route in positive:
        cumulative += route.weight
        if bucket * total < cumulative * BUCKETS:
            return route
    return positive[-1]


def other_route(routes: List[ProviderRoute], provider: str,
                backend: Optional[str] = None) -> Optional[ProviderRoute]:
    """The failover target: first eligible route not named `provider`."""
    for route in eligible_routes(routes, backend):
        if route.provider != provider:
            return route
    return None


def _provider_names(values) -> set:
    if isinstance(values, str):
        values = [values]
    return {
        item.strip().lower() for item in (values or ())
        if isinstance(item, str) and item.strip()
    }


def next_failover_route(routes: List[ProviderRoute], current_provider: Optional[str],
                        backend: Optional[str], tried_providers=None,
                        excluded_providers=None) -> Optional[ProviderRoute]:
    """The next failover route: first eligible route by provider name.

    Skips providers already tried this turn (including `current_provider`) and
    providers excluded by the subscription quota gate. Deterministic and pure.
    """
    tried = _provider_names(tried_providers)
    if isinstance(current_provider, str) and current_provider.strip():
        tried.add(current_provider.strip().lower())
    excluded = _provider_names(excluded_providers)
    for route in eligible_routes(routes, backend):
        name = route.provider.strip().lower() if isinstance(route.provider, str) else route.provider
        if name in tried or name in excluded:
            continue
        return route
    return None


def connection_for(entry: Optional[dict], route: ProviderRoute) -> Optional[dict]:
    """The launch connection `route` contributes to `entry`.

    The route stores the provider origin only; the per-backend protocol mount
    comes from `provider_base_url`. The entry's model stands in when the route
    has none. Eligibility (`route.backends`) is applied when a route is
    selected, not here, so the mount is testable for a backend the route does
    not currently serve.
    """
    entry = entry or {}
    backend = entry.get("backend")
    base_url = provider_base_url(route.base_url, backend)
    if not base_url:
        return None
    return {
        "provider": route.provider,
        "base_url": base_url,
        "model": route.model or (entry.get("model") or ""),
        "api_key": route.api_key,
    }


def routed_entry(entry: Optional[dict], route: ProviderRoute) -> dict:
    """`entry` with the route's connection applied, backend pin preserved."""
    connection = connection_for(entry, route)
    return {**(entry or {}), **(connection or {})}


def resolve_provider_pin(config, provider: Optional[str], backend: Optional[str]) -> str:
    """Validate and normalize an explicit creation-time provider pin.

    The bot must carry a stored route named ``provider`` (case-insensitive) that
    serves ``backend``. Returns the normalized provider name; raises ValueError
    for a missing route, an unknown provider, or a route that does not serve
    the chat's backend. Pure: no database.
    """
    name = (provider or "").strip().lower()
    if not name:
        raise ValueError("provider is required")
    bot_name = getattr(config, "name", None)
    routes = routes_of(config)
    if not routes:
        raise ValueError(f"bot '{bot_name}' has no provider routes")
    route = next((item for item in routes if item.provider == name), None)
    if route is None:
        available = ", ".join(item.provider for item in routes)
        raise ValueError(f"provider '{name}' is not a route of bot '{bot_name}' (routes: {available})")
    if backend not in route.backends:
        served = ", ".join(route.backends)
        raise ValueError(
            f"provider '{name}' does not serve backend '{backend}' on bot '{bot_name}' (backends: {served})"
        )
    return name


def chat_provider_route(config, chat_id: str, pinned: Optional[str] = None,
                        backend: Optional[str] = None) -> Optional[str]:
    """The provider name a chat runs on now, or None when its bot has no routes.

    A stored pin wins; otherwise the deterministic chat-id hash applies. The
    chat's stored backend is used, falling back to the bot's preferred backend
    while the first run has not persisted one yet.
    """
    if config is None or not getattr(config, "routes", None):
        return None
    from storage.dto.bot import preferred_backend

    effective = backend or preferred_backend(config)
    resolved = resolve_chat_provider(config, chat_id, pinned, effective)
    return resolved.route.provider if resolved.route is not None else None


def resolve_chat_provider(config, chat_id: str, pinned: Optional[str] = None,
                          backend: Optional[str] = None,
                          excluded_providers: Optional[Iterable[str]] = None,
                          image_input: bool = False,
                          model_image_capable: Optional[Callable[[str], bool]] = None) -> ChatProvider:
    """The chat's route for `backend`: a pin wins, else the hashed assignment.

    An unknown provider in the pin (the bot was edited) or a pin that does not
    serve this backend falls back to the hash with a log line, never a failed
    launch. `excluded_providers` names route providers the subscription quota
    gate found unhealthy: when an eligible route is excluded and another
    remains, the draw skips them and reports `quota` (the unpaid/subscription
    route falls back to the paid one). An already-pinned chat keeps its pin.
    When excluding providers leaves no eligible route, no unhealthy route is
    selected: the result carries no route and reports `quota_row` so the launch
    falls back to the bot's row-level connection.

    An `image_input` turn keeps the existing pin only when its route is
    image-capable and not quota-excluded; otherwise it draws deterministically
    among image-capable eligible routes and reports `image` so the worker
    persists the fallback pin. No usable image route reports
    `image_unsupported` with no route, never the text-only route.
    """
    routes = routes_of(config)
    if not routes:
        return ChatProvider(None, False, "none")
    name = (pinned or "").strip().lower()
    eligible = eligible_routes(routes, backend)
    excluded = {
        item.strip().lower() for item in (excluded_providers or ())
        if isinstance(item, str) and item.strip()
    }
    if image_input:
        if not eligible:
            return ChatProvider(None, False, "image_unsupported")
        available = [route for route in eligible if route.provider not in excluded]
        fallback_model = getattr(config, "model", None)
        capable = [
            route for route in available
            if route_image_capable(route, model_image_capable, fallback_model)
        ]
        if not capable:
            logger.warning(
                "no image-capable route for backend {} on bot {} (routes: {}); refusing image input",
                backend, getattr(config, "name", None),
                ", ".join(route.provider for route in eligible) or "none",
            )
            return ChatProvider(None, False, "image_unsupported")
        if name:
            for route in capable:
                if route.provider == name:
                    return ChatProvider(route, True, "pin")
            logger.warning(
                "provider pin {} cannot accept image input on bot {}; using an image-capable route",
                name, getattr(config, "name", None),
            )
        route = pick_route(capable, chat_id, backend)
        if route is None:
            return ChatProvider(None, False, "image_unsupported")
        return ChatProvider(route, False, "image")
    if name:
        for route in eligible:
            if route.provider == name:
                return ChatProvider(route, True, "pin")
        if any(route.provider == name for route in routes):
            logger.info(
                "provider pin {} does not serve backend {} on bot {}; using the hashed route",
                name, backend, getattr(config, "name", None),
            )
        else:
            logger.warning(
                "provider pin {} is not a route of bot {}; using the hashed route",
                name, getattr(config, "name", None),
            )
    if excluded and eligible:
        remaining = [route for route in eligible if route.provider not in excluded]
        if not remaining:
            logger.warning(
                "all eligible provider routes for backend {} on bot {} are excluded; "
                "using the bot row connection",
                backend, getattr(config, "name", None),
            )
            return ChatProvider(None, False, "quota_row")
        if len(remaining) < len(eligible):
            route = pick_route(remaining, chat_id, backend)
            return ChatProvider(route, False, "quota")
    route = pick_route(routes, chat_id, backend)
    if route is None:
        logger.error(
            "no provider route serves backend {} on bot {}",
            backend, getattr(config, "name", None),
        )
        return ChatProvider(None, False, "unsupported")
    return ChatProvider(route, False, "hash")


# A terminal provider error that may move to the other route: 5xx, 429 / rate
# limit, quota or usage allowance exhaustion, payment required, or a dropped
# connection. Configuration errors (400/401/403/404/413/422) never match, so
# they surface instead of burning the other provider; a plain context-window
# overflow or model-not-found also stays local.
_RETRYABLE = re.compile(
    r"""
      \b(?:402|429|500|502|503|504|529)\b
    | rate[ _-]?limit
    | quota
    | payment[ _-]required
    | too\ many\ requests
    | throttl
    | overloaded
    | service\ unavailable
    | bad\ gateway
    | gateway\ time-?out
    | internal\ server\ error
    | connection\ (?:reset|refused|aborted|error)
    | econn(?:reset|refused)
    | timed?\ ?out
    | timeout
    | eai_again
    | (?:monthly|weekly|daily|usage|allowance)[ _-]?limit
    | limit\ (?:reached|exceeded)
    | insufficient[ _-](?:quota|balance|credits?)
    | credits?[ _-](?:exhausted|depleted)
    | transport\ failed
    | fetch\ failed
    """,
    re.IGNORECASE | re.VERBOSE,
)


def is_retryable_provider_error(text) -> bool:
    """Whether a terminal turn/error message describes a retryable upstream fault."""
    return isinstance(text, str) and bool(_RETRYABLE.search(text))
