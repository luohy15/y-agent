"""Best-effort OpenRouter price catalog for request cost estimation (todo 4570).

The public catalog (no auth) lists per-token prices as strings. A model that
does not resolve has no price: callers must record `cost_basis='unknown'`,
never a fabricated zero. The catalog is cached at module level for ten
minutes, mirroring the bot module's display-only pricing helper.
"""

import time

import httpx
from loguru import logger

OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"

CATALOG_TTL_SECONDS = 600

_catalog_cache: dict | None = None
_catalog_cached_at = 0.0


def _fetch_uncached() -> dict | None:
    try:
        resp = httpx.get(OPENROUTER_MODELS_URL, timeout=15)
        resp.raise_for_status()
        data = resp.json().get("data") or []
        return {item["id"]: item for item in data if isinstance(item, dict) and item.get("id")}
    except Exception as exc:  # noqa: BLE001 - best-effort catalog; caller degrades
        logger.warning("openrouter pricing catalog fetch failed: {}", type(exc).__name__)
        return None


def fetch_catalog() -> dict | None:
    """The catalog keyed by model id, cached for CATALOG_TTL_SECONDS.

    A failed fetch is not cached, so the next call retries.
    """
    global _catalog_cache, _catalog_cached_at
    now = time.monotonic()
    if _catalog_cache is not None and now - _catalog_cached_at < CATALOG_TTL_SECONDS:
        return _catalog_cache
    catalog = _fetch_uncached()
    if catalog is not None:
        _catalog_cache = catalog
        _catalog_cached_at = now
    return catalog


# OpenRouter routing suffixes are throughput/queue modifiers, not identity.
# `:batch` and `:tee` are real variant identities and stay as recorded.
ROUTING_SUFFIXES = (":nitro", ":floor", ":online", ":free")

# An OpenRouter preset (`<model>@preset/<slug>`) selects routing config, not a
# different model; the model before it is the identity.
PRESET_MARKER = "@preset/"

# Provider-native ids for a model the OpenRouter catalog only lists under its
# own id. Baseten and Fireworks serve the same DeepSeek V4.1 Flash weights under
# their own names (todo 4727), so a usage row would otherwise split one model
# across several rows. Matched case-insensitively, after the routing suffix.
PROVIDER_MODEL_ALIASES = {
    "deepseek-ai/deepseek-v4.1-flash-1017-fast": "deepseek/deepseek-v4.1-flash-1017",
    # A Claude Code transcript records Baseten's self-reported id without the
    # vendor segment, so the same weights would still split into an unpriced
    # second row (todo 4727).
    "deepseek-v4.1-flash-1017-fast": "deepseek/deepseek-v4.1-flash-1017",
    # Fireworks names the two served variants by their trailing slug; the
    # `accounts/fireworks/{routers,models}` path around it is routing, not
    # identity (todo 4727).
    "deepseek-v4p1-flash-1017-ultrafast": "deepseek/deepseek-v4.1-flash-1017",
    "deepseek-v4p1-flash-1017": "deepseek/deepseek-v4.1-flash-1017",
    # Fireworks serves the 1214 refresh under the same path slugs (todo 4785).
    "deepseek-v4p1-flash-1214-ultrafast": "deepseek/deepseek-v4.1-flash-1214",
    "deepseek-v4p1-flash-1214": "deepseek/deepseek-v4.1-flash-1214",
}

# Fireworks addresses a model by path (`accounts/fireworks/routers/<slug>`,
# `accounts/fireworks/models/<slug>`), which the single vendor-segment strip
# below mangled into `fireworks/...` or `models/...` extra rows. These are the
# prefix spellings past writes kept; the trailing slug is the identity.
FIREWORKS_PATH_PREFIXES = (
    "accounts/fireworks/routers/",
    "accounts/fireworks/models/",
    "fireworks/routers/",
    "fireworks/models/",
    "routers/",
    "models/",
)


def fireworks_model_slug(model: str) -> str | None:
    """The model slug of a Fireworks path id, or None for any other id."""
    lowered = model.lower()
    for prefix in FIREWORKS_PATH_PREFIXES:
        if lowered.startswith(prefix) and len(model) > len(prefix):
            return model[len(prefix):]
    return None


# Per-provider token prices for a routed bot (todo 4727), USD per token. The
# OpenRouter catalog lists the model at its own list price, not what Baseten or
# Fireworks charge for the fast tier, so a routed row must be priced by the
# provider that served it. Keyed (ledger source, canonical bare model id).
PROVIDER_PRICES = {
    ("baseten", "deepseek-v4.1-flash-1017"): {
        "prompt": 0.60e-6, "completion": 2.40e-6,
        "cache_read": 0.014e-6, "cache_write": 0.60e-6,
    },
    ("fireworks", "deepseek-v4.1-flash-1017"): {
        "prompt": 1.20e-6, "completion": 4.80e-6,
        "cache_read": 0.024e-6, "cache_write": 1.20e-6,
    },
    # Fireworks has not published 1214 Ultra-fast pricing yet; provisional
    # values are half the 1017 Ultra-fast rate (todo 4785), to be corrected
    # against the first Fireworks bill.
    ("fireworks", "deepseek-v4.1-flash-1214"): {
        "prompt": 0.60e-6, "completion": 2.40e-6,
        "cache_read": 0.012e-6, "cache_write": 0.60e-6,
    },
}


def provider_prices_for(source: str | None, model: str) -> dict | None:
    """The routed provider's per-token prices, or None for an unpriced route."""
    if not source or not model:
        return None
    return PROVIDER_PRICES.get((source, canonical_usage_model(model)))


def strip_routing_suffix(model: str) -> str:
    """Drop a trailing OpenRouter preset or routing suffix, case-insensitively."""
    if not model:
        return model
    lowered = model.lower()
    marker_at = lowered.find(PRESET_MARKER)
    if marker_at > 0:
        return model[:marker_at]
    for suffix in ROUTING_SUFFIXES:
        if lowered.endswith(suffix) and len(model) > len(suffix):
            return model[:-len(suffix)]
    return model


def alias_map(catalog: dict | None) -> dict[str, str]:
    """Provider-dated `canonical_slug` -> its unique plain catalog id.

    OpenRouter's `canonical_slug` is the upstream snapshot id (for example
    `deepseek/deepseek-v4.1-flash-20261017`), while the catalog id y-agent
    configures is the plain prefixed id (`deepseek/deepseek-v4.1-flash-1017`).
    Variant ids (`:free`, `:batch`) and opaque ids (`~...`) are skipped, and a
    canonical slug that maps to more than one plain id is ambiguous and
    omitted: never guess.
    """
    if not catalog:
        return {}
    by_canonical: dict[str, list[str]] = {}
    for model_id, entry in catalog.items():
        if not isinstance(model_id, str) or not model_id:
            continue
        if ":" in model_id or "~" in model_id:
            continue
        canonical = entry.get("canonical_slug") if isinstance(entry, dict) else None
        if not isinstance(canonical, str) or not canonical or canonical == model_id:
            continue
        by_canonical.setdefault(canonical, []).append(model_id)
    return {
        canonical: model_ids[0]
        for canonical, model_ids in by_canonical.items()
        if len(model_ids) == 1
    }


def canonical_usage_model(model: str, aliases: dict | None = None) -> str:
    """The model id a usage row records.

    Routing preset/suffix first (`@preset/<slug>`, `:nitro` / `:floor` /
    `:online` / `:free`), then a static provider-native alias (Baseten's or
    Fireworks' own id for a catalog model, matched on the full id or on the
    trailing slug of a Fireworks path), then the catalog alias map, then the
    vendor prefix (`vendor/name` -> `name`). `:batch` / `:tee` keep their
    suffix. `*`, `unknown`, an id without `/`, and a `~` moving alias pass
    through.
    """
    if not isinstance(model, str) or not model:
        return model
    base = strip_routing_suffix(model)
    base = PROVIDER_MODEL_ALIASES.get(base.lower(), base)
    slug = fireworks_model_slug(base)
    if slug is not None:
        base = PROVIDER_MODEL_ALIASES.get(slug.lower(), base)
    if base in ("*", "unknown") or "/" not in base or base.startswith("~"):
        return base
    resolved = aliases.get(base, base) if aliases else base
    head, rest = resolved.split("/", 1)
    if head.startswith("~") or not rest:
        return resolved
    return rest


def canonical_model_id(model_id: str) -> str:
    """The recorded id for a catalog id: `vendor/name` -> `name`."""
    return model_id.split("/", 1)[1] if "/" in model_id else model_id


def _bare_map(catalog: dict) -> dict[str, str]:
    """Unique bare id -> prefixed catalog id; an ambiguous bare id is omitted."""
    out: dict[str, str] = {}
    ambiguous: set[str] = set()
    for model_id in catalog:
        if not isinstance(model_id, str) or not model_id:
            continue
        if ":" in model_id or "~" in model_id:
            continue
        bare = canonical_model_id(model_id)
        if not bare:
            continue
        if bare in out and out[bare] != model_id:
            ambiguous.add(bare)
        else:
            out[bare] = model_id
    for bare in ambiguous:
        out.pop(bare, None)
    return out


_bare_cache: dict | None = None
_bare_cache_source: dict | None = None


def bare_catalog_map(catalog: dict | None) -> dict[str, str]:
    """Unique bare id -> prefixed catalog id, recomputed per catalog fetch."""
    global _bare_cache, _bare_cache_source
    if not catalog:
        return {}
    if catalog is _bare_cache_source and _bare_cache is not None:
        return _bare_cache
    result = _bare_map(catalog)
    _bare_cache = result
    _bare_cache_source = catalog
    return result


def _catalog_entry(model: str, catalog: dict) -> dict | None:
    """The catalog entry for an exact, routing-suffixed, or bare model id.

    Bare ids resolve through the unique suffix map, so cost estimation still
    works after a row stores the bare id. An ambiguous suffix is unresolved.
    """
    model = strip_routing_suffix(model)
    entry = catalog.get(model)
    if isinstance(entry, dict):
        return entry
    prefixed = bare_catalog_map(catalog).get(model)
    if prefixed is None:
        return None
    entry = catalog.get(prefixed)
    return entry if isinstance(entry, dict) else None


def _per_token(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    return price if price >= 0 else None


def prices_for(model: str, catalog: dict | None = None) -> dict | None:
    """Per-token prices for `model`, or None when unresolved."""
    if not model:
        return None
    catalog = catalog if catalog is not None else fetch_catalog()
    if not catalog:
        return None
    entry = _catalog_entry(model, catalog)
    if entry is None:
        return None
    pricing = entry.get("pricing")
    if not isinstance(pricing, dict):
        return None
    prompt = _per_token(pricing.get("prompt"))
    completion = _per_token(pricing.get("completion"))
    if prompt is None and completion is None:
        return None
    return {
        "prompt": prompt,
        "completion": completion,
        "cache_read": _per_token(pricing.get("input_cache_read")),
        "cache_write": _per_token(pricing.get("input_cache_write")),
    }


def estimate_cost_usd(model: str, input_tokens, output_tokens,
                      cache_read_tokens, cache_write_tokens,
                      catalog: dict | None = None,
                      source: str | None = None) -> float | None:
    """Estimated USD for one request, or None when the model has no price.

    A NULL counter contributes nothing. The result is `estimated`, never a
    measured figure. `source` is the ledger pipe: a routed provider is priced
    from `PROVIDER_PRICES` before the OpenRouter catalog, because the catalog
    price is the model list price, not the provider's fast-tier price.
    """
    prices = provider_prices_for(source, model) or prices_for(model, catalog)
    if prices is None:
        return None
    total = 0.0
    total += (input_tokens or 0) * (prices["prompt"] or 0.0)
    total += (output_tokens or 0) * (prices["completion"] or 0.0)
    total += (cache_read_tokens or 0) * (prices["cache_read"] or 0.0)
    total += (cache_write_tokens or 0) * (prices["cache_write"] or 0.0)
    return round(total, 10)
