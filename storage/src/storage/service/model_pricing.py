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
    entry = catalog.get(model)
    if not isinstance(entry, dict):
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
                      catalog: dict | None = None) -> float | None:
    """Estimated USD for one request, or None when the model has no price.

    A NULL counter contributes nothing. The result is `estimated`, never a
    measured figure.
    """
    prices = prices_for(model, catalog)
    if prices is None:
        return None
    total = 0.0
    total += (input_tokens or 0) * (prices["prompt"] or 0.0)
    total += (output_tokens or 0) * (prices["completion"] or 0.0)
    total += (cache_read_tokens or 0) * (prices["cache_read"] or 0.0)
    total += (cache_write_tokens or 0) * (prices["cache_write"] or 0.0)
    return round(total, 10)
