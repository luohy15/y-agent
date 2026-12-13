import hashlib
import math
import re
from dataclasses import dataclass, asdict
from typing import Dict, List, Optional
from urllib.parse import urlsplit, urlunsplit

DEFAULT_OPENROUTER_CONFIG = {
    "provider": {
        "sort": "throughput"
    }
}

@dataclass
class BotConfig:
    name: str
    base_url: str = ""
    api_key: str = ""
    api_type: Optional[str] = None
    backend: Optional[str] = None
    backends: Optional[List[Dict]] = None
    # In-process provider routing (todo 4727). Authoritative over the entry's
    # base_url/model/key while present; see storage.service.llm_routing.
    routes: Optional[List[Dict]] = None
    model: str = ""
    description: Optional[str] = None
    openrouter_config: Optional[Dict] = None
    prompts: Optional[List[str]] = None
    max_tokens: Optional[int] = None
    resume_context_limit: Optional[int] = None
    custom_api_path: Optional[str] = None
    tier: Optional[str] = None
    tiers: Optional[Dict[str, Optional[float]]] = None
    type: Optional[str] = None
    route_weight: Optional[float] = None
    subscription_tiers: Optional[Dict[str, Optional[float]]] = None
    enabled: bool = True
    ref_bot_name: Optional[str] = None
    sub_ref_bot_name: Optional[str] = None
    effort_levels: Optional[List[str]] = None
    effort_evidence: Optional[str] = None
    effort_binding: Optional[str] = None

    @property
    def effort_stale(self) -> bool:
        return self.effort_levels is not None and self.effort_binding != effort_binding(self)

    @classmethod
    def from_dict(cls, data: Dict) -> 'BotConfig':
        return cls(**{k: v for k, v in data.items() if k != "effort_stale"})

    def to_dict(self) -> Dict:
        result = {}
        for k, v in asdict(self).items():
            # enabled is a boolean default True — always include it so the
            # receiver can tell explicit False from a missing key.
            if v is not None or k == "enabled":
                result[k] = v
        result["effort_stale"] = self.effort_stale
        return result


TIERS = ("tier0", "tier1", "tier2", "tier3")


def normalize_tier_weights(tiers: Optional[Dict[str, Optional[float]]], tier: Optional[str] = None,
                           route_weight: Optional[float] = None) -> Dict[str, Optional[float]]:
    """Validate a full write, accepting legacy single-tier input when omitted."""
    values = tiers if tiers is not None else {tier or "tier3": route_weight}
    if not isinstance(values, dict) or not values or any(key not in TIERS for key in values):
        raise ValueError("tiers must be a nonempty map of tier0, tier1, tier2, tier3")
    for weight in values.values():
        if weight is not None and (
            isinstance(weight, bool) or not isinstance(weight, (int, float))
            or weight < 0 or not math.isfinite(weight)
        ):
            raise ValueError("tier weights must be finite nonnegative numbers or null")
    return dict(sorted(values.items()))


def tier_weights_of(config) -> Dict[str, Optional[float]]:
    """Read malformed/legacy rows safely and detect either legacy mirror drifting."""
    try:
        normalized = normalize_tier_weights(getattr(config, "tiers", None))
        strongest = next(iter(normalized))
        if strongest == config.tier and normalized[strongest] == config.route_weight:
            return normalized
    except (ValueError, TypeError, OverflowError):
        pass
    tier = config.tier if config.tier in TIERS else "tier3"
    return {tier: config.route_weight}


def subscription_tiers_of(config) -> Optional[Dict[str, Optional[float]]]:
    tiers = getattr(config, "subscription_tiers", None)
    if tiers is None:
        return None
    try:
        return normalize_tier_weights(tiers)
    except (ValueError, TypeError, OverflowError):
        return None


def tiers_of(config) -> List[str]:
    return list(tier_weights_of(config))


AGENTIC_BACKENDS = ("claude_code", "codex", "pi", "dsh")
# The connection-entry cap is independent of how many agentic backends exist.
MAX_BACKEND_ENTRIES = 3
_ENTRY_KEYS = {"backend", "base_url", "model"}


def _row_backend(config) -> str:
    return getattr(config, "backend", None) or getattr(config, "api_type", None) or "claude_code"


def _row_entry(config) -> dict:
    entry = {"backend": _row_backend(config), "base_url": (getattr(config, "base_url", None) or "").strip()}
    model = (getattr(config, "model", None) or "").strip()
    if model:
        entry["model"] = model
    return entry


def _parse_entries(value, *, strict: bool, row_model: str = "") -> Optional[List[dict]]:
    try:
        if not isinstance(value, list) or not 1 <= len(value) <= MAX_BACKEND_ENTRIES:
            raise ValueError("backends must be 1 to 3 connection entries")
        cleaned = []
        seen = set()
        for index, item in enumerate(value):
            if not isinstance(item, dict):
                raise ValueError("backends entries must be objects")
            unknown = set(item) - _ENTRY_KEYS
            if unknown:
                raise ValueError(f"unknown key {sorted(unknown)[0]}")
            backend = item.get("backend")
            base_url = item.get("base_url")
            model = item.get("model")
            if not isinstance(backend, str) or backend not in AGENTIC_BACKENDS:
                raise ValueError("backend must be claude_code, codex, pi or dsh")
            if backend in seen:
                raise ValueError(f"duplicate backend {backend}")
            if not isinstance(base_url, str) or not base_url.strip():
                raise ValueError("base_url is required")
            if model is not None and (not isinstance(model, str) or not model.strip()):
                raise ValueError("model must be non-empty when set")
            seen.add(backend)
            entry = {"backend": backend, "base_url": base_url.strip()}
            if isinstance(model, str) and model.strip():
                entry["model"] = model.strip()
            elif index == 0 and row_model:
                entry["model"] = row_model
            cleaned.append(entry)
        return cleaned
    except ValueError:
        if strict:
            raise
        return None


def normalize_backends(backends, *, backend: Optional[str] = None, api_type: Optional[str] = None,
                       base_url: Optional[str] = None, model: Optional[str] = None):
    """Validate a write. Returns ``(array or None, backend, base_url, model)``.

    A missing array leaves the row columns as the single derived entry. A
    present array mirrors entry 0 into those columns. Inline bots cannot set
    an array. Malformed stored rows are repaired by ``backend_entries_of``.
    """
    preferred = backend or api_type or "claude_code"
    row_base = (base_url or "").strip()
    row_model = (model or "").strip()
    if backends is None:
        return None, preferred, row_base, row_model
    if preferred not in AGENTIC_BACKENDS:
        raise ValueError("inline backends cannot set backends")
    cleaned = _parse_entries(backends, strict=True, row_model=row_model)
    first = cleaned[0]
    return cleaned, first["backend"], first["base_url"], first.get("model") or ""


def stored_backends_of(config) -> Optional[List[dict]]:
    """The valid stored array, or None when the row columns are the single entry."""
    stored = getattr(config, "backends", None)
    if stored is None or _row_backend(config) not in AGENTIC_BACKENDS:
        return None
    return _parse_entries(stored, strict=False)


# In-process provider routes (todo 4727). A route may only serve backends whose
# protocol mount is known; default is all three agentic relay backends.
ROUTE_BACKENDS = ("claude_code", "codex", "dsh")
_ROUTE_KEYS = {"provider", "base_url", "model", "api_key", "weight", "backends"}


def _parse_routes(value, *, strict: bool) -> Optional[List[dict]]:
    try:
        if not isinstance(value, list) or not value:
            raise ValueError("routes must be a nonempty list")
        cleaned = []
        seen = set()
        for item in value:
            if not isinstance(item, dict):
                raise ValueError("routes entries must be objects")
            unknown = set(item) - _ROUTE_KEYS
            if unknown:
                raise ValueError(f"unknown key {sorted(unknown)[0]}")
            provider = item.get("provider")
            if not isinstance(provider, str) or not provider.strip():
                raise ValueError("provider is required")
            provider = provider.strip().lower()
            if provider in seen:
                raise ValueError(f"duplicate provider {provider}")
            base_url = item.get("base_url")
            api_key = item.get("api_key")
            model = item.get("model")
            weight = item.get("weight")
            if not isinstance(base_url, str) or not base_url.strip():
                raise ValueError("base_url is required")
            if not isinstance(api_key, str) or not api_key.strip():
                raise ValueError("api_key is required")
            if not isinstance(model, str) or not model.strip():
                raise ValueError("model is required")
            if isinstance(weight, bool) or not isinstance(weight, (int, float)) or (
                    weight <= 0 or not math.isfinite(weight)):
                raise ValueError("weight must be a finite positive number")
            backends = item.get("backends")
            if backends is None:
                backends = list(ROUTE_BACKENDS)
            elif not isinstance(backends, list) or not backends:
                raise ValueError("backends must be a nonempty list of claude_code, codex, dsh")
            elif any(not isinstance(name, str) or name not in ROUTE_BACKENDS for name in backends) or (
                    len(set(backends)) != len(backends)):
                raise ValueError("backends must list claude_code, codex, dsh without repeats")
            seen.add(provider)
            cleaned.append({
                "provider": provider,
                "base_url": base_url.strip().rstrip("/"),
                "model": model.strip(),
                "api_key": api_key.strip(),
                # Canonical order keeps a stored row byte-stable across writes.
                "weight": float(weight),
                "backends": [name for name in ROUTE_BACKENDS if name in backends],
            })
        return cleaned
    except ValueError:
        if strict:
            raise
        return None


def normalize_routes(routes) -> Optional[List[dict]]:
    """Validate a write. Returns the cleaned list, or None when unset."""
    if routes is None:
        return None
    return _parse_routes(routes, strict=True)


def stored_routes_of(config) -> Optional[List[dict]]:
    """The valid stored provider routes, or None when the bot has none."""
    stored = getattr(config, "routes", None)
    if stored is None:
        return None
    return _parse_routes(stored, strict=False)


def backend_entries_of(config) -> List[dict]:
    """Stored array when valid, otherwise one entry derived from the row columns."""
    return stored_backends_of(config) or [_row_entry(config)]


def preferred_backend(config) -> str:
    """Entry 0. A NULL array uses the row backend, and both NULL means claude_code."""
    return backend_entries_of(config)[0]["backend"]


def entry_names(config) -> List[str]:
    return [entry["backend"] for entry in backend_entries_of(config)]


def has_relay_only_entry(config) -> bool:
    return any(backend in ("codex", "pi", "dsh") for backend in entry_names(config))


def entry_for(config, backend: str) -> dict:
    """The connection entry for ``backend``. A miss lists the bot's entries."""
    entries = backend_entries_of(config)
    for entry in entries:
        if entry["backend"] == backend:
            if entry.get("model"):
                return dict(entry)
            model = (getattr(config, "model", None) or "").strip()
            if model:
                return {**entry, "model": model}
            return dict(entry)
    from agent.config import BackendMismatchError
    raise BackendMismatchError(
        bot_name=getattr(config, "name", None),
        chat_backend=backend,
        entries=entries,
    )


def tier_weight(config, tier: str) -> Optional[float]:
    return tier_weights_of(config).get(tier)


EFFORT_LEVELS = frozenset({"low", "medium", "high", "xhigh", "max"})


def effort_binding(config) -> str:
    """Bind a declaration to provider identity, not credentials or routing weight."""
    identity = "|".join((
        config.backend or config.api_type or "",
        (config.model or "").strip(),
        (config.base_url or "").strip().rstrip("/"),
    ))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def effective_effort_levels(config) -> List[str]:
    if config.effort_binding != effort_binding(config):
        return []
    return config.effort_levels or []


def _is_openrouter_routed(bot_config) -> bool:
    """Whether a bot's requests are ultimately routed to OpenRouter.

    Covers both the stock OpenRouter endpoint and the Cloudflare AI Gateway
    passthrough (base_url ending in `/openrouter`, api_key `sk-or-...`).
    """
    base_url = (getattr(bot_config, "base_url", None) or "").strip().rstrip("/")
    api_key = (getattr(bot_config, "api_key", None) or "").strip()
    return base_url.endswith("/openrouter") or api_key.startswith("sk-or-")


def effective_openrouter_config(bot_config) -> Optional[Dict]:
    """The bot's explicit openrouter_config, else the throughput default for
    OpenRouter-routed bots (so every OpenRouter bot defaults to throughput while
    keeping a per-bot override). Returns None when neither applies."""
    explicit = getattr(bot_config, "openrouter_config", None)
    if explicit:
        return explicit
    if _is_openrouter_routed(bot_config):
        return DEFAULT_OPENROUTER_CONFIG
    return None


# Provider prefs and service tier a launch may inject (todo 4752). The stored
# shape is `{"provider": {...}, "service_tier": "<tier>"}`; writes are strict
# and reads are lenient, so a malformed row never fails a launch.
OPENROUTER_PROVIDER_KEYS = frozenset({
    "order", "only", "ignore", "allow_fallbacks", "sort", "require_parameters",
})
OPENROUTER_PROVIDER_LIST_KEYS = ("order", "only", "ignore")
OPENROUTER_PROVIDER_SORTS = frozenset({"price", "throughput", "latency"})
OPENROUTER_SERVICE_TIERS = frozenset({"default", "flex", "priority", "fast", "ultrafast"})
OPENROUTER_CONFIG_KEYS = frozenset({"provider", "service_tier"})
OPENROUTER_MAX_SLUGS = 16
OPENROUTER_MAX_SLUG_LENGTH = 64
_OPENROUTER_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*(/[a-z0-9][a-z0-9._-]*)*$")


def _openrouter_slug_list(value, key: str) -> List[str]:
    if not isinstance(value, list) or not 1 <= len(value) <= OPENROUTER_MAX_SLUGS:
        raise ValueError(
            f"openrouter_config.provider.{key} must be a list of 1-{OPENROUTER_MAX_SLUGS} provider slugs"
        )
    slugs: List[str] = []
    for slug in value:
        if (not isinstance(slug, str) or len(slug) > OPENROUTER_MAX_SLUG_LENGTH
                or not _OPENROUTER_SLUG_RE.match(slug)):
            raise ValueError(f"openrouter_config.provider.{key}: invalid provider slug {slug!r}")
        slugs.append(slug)
    return list(dict.fromkeys(slugs))


def _lenient_slug_list(value) -> Optional[List[str]]:
    if not isinstance(value, list) or not 1 <= len(value) <= OPENROUTER_MAX_SLUGS:
        return None
    slugs = [
        slug for slug in value
        if isinstance(slug, str) and len(slug) <= OPENROUTER_MAX_SLUG_LENGTH
        and _OPENROUTER_SLUG_RE.match(slug)
    ]
    return list(dict.fromkeys(slugs)) or None


def normalize_openrouter_config(value: Optional[Dict]) -> Optional[Dict]:
    """Validate and canonicalize one stored `openrouter_config` (strict).

    Only `provider` (the closed routing subset) and top-level `service_tier`
    are accepted; any other key, a malformed slug list or an unknown tier
    raises `ValueError`, which the bot write paths surface as a 422. An absent
    or empty object normalizes to `None` so "no config" has one spelling.
    """
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("openrouter_config must be a JSON object")
    unknown = sorted(set(value) - OPENROUTER_CONFIG_KEYS)
    if unknown:
        raise ValueError(f"openrouter_config keys not allowed: {', '.join(unknown)}")
    result: Dict = {}
    provider = value.get("provider")
    if provider is not None:
        if not isinstance(provider, dict):
            raise ValueError("openrouter_config.provider must be a JSON object")
        unknown = sorted(set(provider) - OPENROUTER_PROVIDER_KEYS)
        if unknown:
            raise ValueError(f"openrouter_config.provider keys not allowed: {', '.join(unknown)}")
        clean: Dict = {}
        for key in OPENROUTER_PROVIDER_LIST_KEYS:
            if key in provider:
                clean[key] = _openrouter_slug_list(provider[key], key)
        for key in ("allow_fallbacks", "require_parameters"):
            if key in provider:
                if not isinstance(provider[key], bool):
                    raise ValueError(f"openrouter_config.provider.{key} must be a boolean")
                clean[key] = provider[key]
        if "sort" in provider:
            if provider["sort"] not in OPENROUTER_PROVIDER_SORTS:
                raise ValueError(
                    "openrouter_config.provider.sort must be price, throughput or latency"
                )
            clean["sort"] = provider["sort"]
        if clean:
            result["provider"] = clean
    if "service_tier" in value:
        tier = value["service_tier"]
        if tier is not None:
            if tier not in OPENROUTER_SERVICE_TIERS:
                raise ValueError(
                    "openrouter_config.service_tier must be one of "
                    + ", ".join(sorted(OPENROUTER_SERVICE_TIERS))
                )
            result["service_tier"] = tier
    return result or None


def _explicit_openrouter_config(bot_config) -> Optional[Dict]:
    value = getattr(bot_config, "openrouter_config", None)
    return value if isinstance(value, dict) else None


def provider_prefs(bot_config) -> Optional[Dict]:
    """The bot's explicit `provider` prefs, validated leniently.

    Deliberately ignores the throughput default from
    `effective_openrouter_config`: only an explicit row injects routing, so a
    launch stays byte-identical when the user configured nothing (todo 4752).
    A malformed row yields `None` instead of raising.
    """
    config = _explicit_openrouter_config(bot_config)
    provider = (config or {}).get("provider")
    if not isinstance(provider, dict):
        return None
    clean: Dict = {}
    for key in OPENROUTER_PROVIDER_LIST_KEYS:
        slugs = _lenient_slug_list(provider.get(key)) if key in provider else None
        if slugs:
            clean[key] = slugs
    for key in ("allow_fallbacks", "require_parameters"):
        if isinstance(provider.get(key), bool):
            clean[key] = provider[key]
    if provider.get("sort") in OPENROUTER_PROVIDER_SORTS:
        clean["sort"] = provider["sort"]
    return clean or None


def service_tier_pref(bot_config) -> Optional[str]:
    """The bot's explicit top-level `service_tier`, or None when unset/bad."""
    config = _explicit_openrouter_config(bot_config)
    tier = (config or {}).get("service_tier")
    return tier if tier in OPENROUTER_SERVICE_TIERS else None


def strip_nitro(model: Optional[str]) -> str:
    """The model without OpenRouter's `:nitro` throughput variant suffix."""
    if not isinstance(model, str):
        return ""
    return model[:-len(":nitro")] if model.endswith(":nitro") else model


def routing_pinned(bot_config) -> bool:
    """Whether provider routing or a service tier was explicitly pinned."""
    prefs = provider_prefs(bot_config) or {}
    return bool(prefs.get("only") or prefs.get("order") or service_tier_pref(bot_config))


def dsh_openrouter_routing(bot_config, model: Optional[str], openrouter: bool):
    """The (provider prefs, service tier, model) an OpenRouter dsh launch uses.

    No explicit config keeps `(None, None, model)` so the patch and request
    bytes do not change. A pin on `only`/`order` or a `service_tier` conflicts
    with the `:nitro` variant (it sorts by throughput and admits priority
    endpoints), so the suffix is dropped; a lone `provider.sort` keeps the
    caller's model string untouched.
    """
    if not openrouter:
        return None, None, model
    prefs = provider_prefs(bot_config)
    tier = service_tier_pref(bot_config)
    if prefs is None and tier is None:
        return None, None, model
    if (prefs or {}).get("only") or (prefs or {}).get("order") or tier is not None:
        model = strip_nitro(model)
    return prefs, tier, model


# Known providers ignore the stored path. An empty mount means the bare origin.
# Fireworks and Baseten are per-provider routing targets (todo 4727): a route
# stores the origin only, and each backend gets its own protocol mount.
_PROVIDER_PATHS = {
    "api.deepseek.com": {"claude_code": "/anthropic", "pi": "/anthropic", "dsh": "/anthropic", "codex": "", "openai": ""},
    "openrouter.ai": {"claude_code": "/api", "pi": "/api", "codex": "/api/v1", "openai": "/api/v1"},
    "api.fireworks.ai": {"claude_code": "/inference", "dsh": "/inference", "codex": "/inference/v1"},
    "inference.baseten.co": {"claude_code": "", "dsh": "", "codex": "/v1"},
}


def _provider_paths(base_url: str) -> Optional[Dict[str, str]]:
    host = (urlsplit(base_url).hostname or "").lower()
    return _PROVIDER_PATHS.get(host)


def provider_base_url(base_url: Optional[str], backend: Optional[str], api_key: Optional[str] = None) -> str:
    """Protocol base for one entry. Unknown host or backend stays unchanged.

    An empty URL stays empty. A known provider replaces any stored path with
    the canonical mount for ``backend``. ``api_key`` is accepted for symmetry
    with callers but no longer selects a provider.
    """
    raw = (base_url or "").strip()
    if not raw:
        return ""
    paths = _provider_paths(raw)
    if paths is None or backend not in paths:
        return raw
    parts = urlsplit(raw)
    if not parts.scheme or not parts.hostname:
        return raw
    return urlunsplit((parts.scheme, parts.netloc, paths[backend], "", "")).rstrip("/")


def provider_pipe_of(base_url: Optional[str], api_key: Optional[str] = None) -> Optional[str]:
    """The ingestion pipe a bot's requests travel through (todo 4570).

    ``openrouter`` for the stock OpenRouter API and the Cloudflare AI Gateway
    passthrough, ``deepseek`` for the DeepSeek official Anthropic mount,
    ``fireworks`` / ``baseten`` for a per-provider route (todo 4727), ``relay``
    for a legacy ``cr_`` relay key still in a bot config, else None.
    This is the transcript/turn ledger `source`. The relay value only labels
    traffic that has not been repointed yet; no relay deployment is assumed.
    """
    raw = (base_url or "").strip().lower()
    if not raw:
        return None
    host = (urlsplit(raw).hostname or "").lower()
    if host == "openrouter.ai" or raw.rstrip("/").endswith("/openrouter"):
        return "openrouter"
    if (api_key or "").strip().startswith("sk-or-"):
        return "openrouter"
    if host == "api.deepseek.com":
        return "deepseek"
    if host == "api.fireworks.ai":
        return "fireworks"
    if host == "inference.baseten.co":
        return "baseten"
    if (api_key or "").strip().startswith("cr_"):
        return "relay"
    return None


def _throughput_enabled(bot_config) -> bool:
    """True when the effective OpenRouter config selects providers by throughput."""
    config = effective_openrouter_config(bot_config)
    if not config:
        return False
    provider = config.get("provider", config)
    if not isinstance(provider, dict):
        return False
    return provider.get("sort") == "throughput"
