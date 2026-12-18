"""In-process provider routing for one bot (todo 4727).

A bot may carry `bot_config.routes`: a list of upstream providers that serve
the same model over the same backend protocol. One chat is pinned to exactly
one route per turn, chosen deterministically from `chat_id` (no write on the
happy path); a retryable upstream failure pins the other route on
`chat.provider_route` and keeps it there for the chat's lifetime. Both
providers cache prompt prefixes implicitly, so a chat must not alternate
routes on its own.

This module is pure: no HTTP, no database. The worker applies the result to
a launch entry, and the ledger derives its `source` from the same resolver.
"""

import hashlib
import re
from dataclasses import dataclass
from typing import List, Optional

from loguru import logger

from storage.dto.bot import provider_base_url, stored_routes_of

BUCKETS = 1000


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


def _bucket(chat_id: str) -> int:
    digest = hashlib.sha256((chat_id or "").encode("utf-8")).hexdigest()
    return int(digest, 16) % BUCKETS


def pick_route(routes: List[ProviderRoute], chat_id: str,
               backend: Optional[str] = None) -> Optional[ProviderRoute]:
    """Deterministic weighted assignment of `chat_id` over the eligible routes.

    Weights are relative, so 40/60, 4/6 and 0.4/0.6 all give the same split.
    """
    chosen = eligible_routes(routes, backend)
    if not chosen:
        return None
    total = sum(route.weight for route in chosen)
    if total <= 0:
        return chosen[0]
    bucket = _bucket(chat_id)
    cumulative = 0.0
    for route in chosen:
        cumulative += route.weight
        if bucket * total < cumulative * BUCKETS:
            return route
    return chosen[-1]


def other_route(routes: List[ProviderRoute], provider: str,
                backend: Optional[str] = None) -> Optional[ProviderRoute]:
    """The failover target: first eligible route not named `provider`."""
    for route in eligible_routes(routes, backend):
        if route.provider != provider:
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


def resolve_chat_provider(config, chat_id: str, pinned: Optional[str] = None,
                          backend: Optional[str] = None) -> ChatProvider:
    """The chat's route for `backend`: a pin wins, else the hashed assignment.

    An unknown provider in the pin (the bot was edited) or a pin that does not
    serve this backend falls back to the hash with a log line, never a failed
    launch.
    """
    routes = routes_of(config)
    if not routes:
        return ChatProvider(None, False, "none")
    name = (pinned or "").strip().lower()
    if name:
        for route in eligible_routes(routes, backend):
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
