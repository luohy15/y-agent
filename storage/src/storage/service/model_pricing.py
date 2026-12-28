"""Best-effort OpenRouter price catalog for request cost estimation (todo 4570).

The public catalog (no auth) lists per-token prices as strings. A model that
does not resolve has no price: callers must record `cost_basis='unknown'`,
never a fabricated zero. The catalog is cached at module level for ten
minutes, mirroring the bot module's display-only pricing helper.
"""

import math
import re
import time
from datetime import date, datetime, timezone

from loguru import logger

from storage.util import _time_filter_tz

OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"

CATALOG_TTL_SECONDS = 600

# Owner-configured aliases and routed-provider prices live in one
# `user_preference` row (todo 4785), validated on write and ignored with a
# warning on read so a malformed row never breaks a usage write.
PRICING_PREFERENCE_KEY = "model_pricing"
_PRICE_KEYS = ("prompt", "completion", "cache_read", "cache_write")
_OVERRIDE_KEYS = ("aliases", "provider_prices", "flat_subscriptions")
_FLAT_ENTRY_KEYS = ("monthly_fee_usd", "started_at")
_ALIAS_WINDOW_KEYS = ("from", "to", "model")
_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_catalog_cache: dict | None = None
_catalog_cached_at = 0.0


def _fetch_uncached() -> dict | None:
    import httpx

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

# AI Ping appends routing directives after the model name as a colon grammar
# (`model:sort:params`, for example `model:latency:provider=DeepSeek,nofallback`;
# todo 4929). They select a provider or sort order, not a different model.
AIPING_SORT_METHODS = frozenset({
    "latency",
    "throughput",
    "price_multiplier",
    "input_price",
    "output_price",
    "input_length",
})
_AIPING_PARAM_RE = re.compile(
    r"^(?:"
    r"nofallback"
    r"|allow_fallbacks=(?:true|false)"
    r"|(?:provider|only|ignore)=[^,=]+"
    r"|(?:latency|throughput|multiplier|input_length)(?:<=|>=|<|>)\d+(?:\.\d+)?"
    r")$"
)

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
    # AI Ping serves the same DeepSeek V4.1 Flash 1214 weights under its bare
    # slug; without this alias a leader row storing that slug would split into
    # an unpriced second model next to the OpenRouter id (todo 4929).
    "deepseek-v4.1-flash-1214": "deepseek/deepseek-v4.1-flash-1214",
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
}


def _validate_price_entry(entry, where: str) -> dict:
    if not isinstance(entry, dict):
        raise ValueError(f"{where} must be an object")
    if set(entry) != set(_PRICE_KEYS):
        raise ValueError(f"{where} must have exactly the keys {', '.join(_PRICE_KEYS)}")
    prices = {}
    for key in _PRICE_KEYS:
        value = entry[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{where}.{key} must be a number")
        price = float(value)
        if not math.isfinite(price) or price < 0:
            raise ValueError(f"{where}.{key} must be a finite non-negative number")
        prices[key] = price
    return prices


def _parse_alias_bound(value, where: str) -> datetime:
    """A window bound in UTC: `YYYY-MM-DD` at deployment-local midnight, or an
    ISO datetime that carries its own timezone."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where} must be a nonempty date or ISO datetime string")
    text = value.strip()
    if _DATE_ONLY_RE.fullmatch(text):
        try:
            day = date.fromisoformat(text)
        except ValueError as exc:
            raise ValueError(f"{where} must be YYYY-MM-DD or an ISO datetime with timezone") from exc
        start = datetime(day.year, day.month, day.day, tzinfo=_time_filter_tz())
        return start.astimezone(timezone.utc)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{where} must be YYYY-MM-DD or an ISO datetime with timezone") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{where} ISO datetime must include a timezone")
    return parsed.astimezone(timezone.utc)


def _validate_alias_windows(windows, where: str) -> list[dict]:
    """Validate an alias time-window list: from inclusive, to exclusive."""
    if not isinstance(windows, list) or not windows:
        raise ValueError(f"{where} must be a nonempty string or a nonempty list of windows")
    normalized = []
    spans = []
    for index, window in enumerate(windows):
        spot = f"{where}[{index}]"
        if not isinstance(window, dict):
            raise ValueError(f"{spot} must be an object")
        unknown = set(window) - set(_ALIAS_WINDOW_KEYS)
        if unknown:
            raise ValueError(f"{spot} has unknown keys: {', '.join(sorted(unknown))}")
        if "model" not in window:
            raise ValueError(f"{spot} must have the key model")
        model = window["model"]
        if not isinstance(model, str) or not model.strip():
            raise ValueError(f"{spot}.model must be a nonempty canonical model id")
        if "from" not in window:
            raise ValueError(f"{spot} must have the key from")
        start = _parse_alias_bound(window["from"], f"{spot}.from")
        end = None
        if window.get("to") is not None:
            end = _parse_alias_bound(window["to"], f"{spot}.to")
            if end <= start:
                raise ValueError(f"{spot}.to must be after from")
        entry = {"from": window["from"].strip(), "model": model.strip()}
        if end is not None:
            entry["to"] = window["to"].strip()
        normalized.append(entry)
        spans.append((start, end))
    spans.sort(key=lambda span: span[0])
    for previous, current in zip(spans, spans[1:], strict=False):
        if previous[1] is None or current[0] < previous[1]:
            raise ValueError(f"{where} windows must not overlap")
    return normalized


def validate_overrides(value) -> dict:
    """Validate and normalize the `model_pricing` preference payload.

    Raises ValueError on anything malformed; the write path refuses the value
    instead of storing config that usage writes would have to ignore.
    """
    if not isinstance(value, dict):
        raise ValueError("model_pricing must be a JSON object")
    unknown = set(value) - set(_OVERRIDE_KEYS)
    if unknown:
        raise ValueError(f"model_pricing has unknown keys: {', '.join(sorted(unknown))}")
    raw_aliases = value.get("aliases", {})
    if raw_aliases is None:
        raw_aliases = {}
    if not isinstance(raw_aliases, dict):
        raise ValueError("aliases must be an object")
    aliases = {}
    for provider_id, canonical in raw_aliases.items():
        if not isinstance(provider_id, str) or not provider_id.strip():
            raise ValueError("aliases keys must be nonempty strings")
        if isinstance(canonical, list):
            aliases[provider_id.strip()] = _validate_alias_windows(
                canonical, f"aliases.{provider_id}")
        elif isinstance(canonical, str) and canonical.strip():
            aliases[provider_id.strip()] = canonical.strip()
        else:
            raise ValueError(
                f"aliases.{provider_id} must be a nonempty canonical model id or a list of windows")
    raw_prices = value.get("provider_prices", {})
    if raw_prices is None:
        raw_prices = {}
    if not isinstance(raw_prices, dict):
        raise ValueError("provider_prices must be an object")
    provider_prices = {}
    for source, models in raw_prices.items():
        if not isinstance(source, str) or not source.strip():
            raise ValueError("provider_prices keys must be nonempty source names")
        if not isinstance(models, dict):
            raise ValueError(f"provider_prices.{source} must be an object")
        entries = {}
        for model, price in models.items():
            if not isinstance(model, str) or not model.strip():
                raise ValueError(f"provider_prices.{source} model keys must be nonempty strings")
            entries[model.strip()] = _validate_price_entry(
                price, f"provider_prices.{source}.{model}")
        provider_prices[source.strip()] = entries
    raw_flat = value.get("flat_subscriptions", {})
    if raw_flat is None:
        raw_flat = {}
    if not isinstance(raw_flat, dict):
        raise ValueError("flat_subscriptions must be an object")
    flat_subscriptions = {}
    for source, entry in raw_flat.items():
        if not isinstance(source, str) or not source.strip():
            raise ValueError("flat_subscriptions keys must be nonempty source names")
        if not isinstance(entry, dict):
            raise ValueError(f"flat_subscriptions.{source} must be an object")
        unknown_flat = set(entry) - set(_FLAT_ENTRY_KEYS)
        if unknown_flat:
            raise ValueError(
                f"flat_subscriptions.{source} has unknown keys: "
                f"{', '.join(sorted(unknown_flat))}")
        if "monthly_fee_usd" not in entry:
            raise ValueError(
                f"flat_subscriptions.{source} must have the key monthly_fee_usd")
        fee = entry["monthly_fee_usd"]
        if isinstance(fee, bool) or not isinstance(fee, (int, float)):
            raise ValueError(
                f"flat_subscriptions.{source}.monthly_fee_usd must be a number")
        fee = float(fee)
        if not math.isfinite(fee) or fee < 0:
            raise ValueError(
                f"flat_subscriptions.{source}.monthly_fee_usd must be a finite non-negative number")
        normalized = {"monthly_fee_usd": fee}
        if "started_at" in entry:
            started_at = entry["started_at"]
            if not isinstance(started_at, str) or not _DATE_ONLY_RE.fullmatch(started_at):
                raise ValueError(
                    f"flat_subscriptions.{source}.started_at must be YYYY-MM-DD")
            try:
                date.fromisoformat(started_at)
            except ValueError as exc:
                raise ValueError(
                    f"flat_subscriptions.{source}.started_at must be YYYY-MM-DD") from exc
            normalized["started_at"] = started_at
        flat_subscriptions[source.strip()] = normalized
    return {
        "aliases": aliases,
        "provider_prices": provider_prices,
        "flat_subscriptions": flat_subscriptions,
    }


def _empty_overrides() -> dict:
    return {"aliases": {}, "provider_prices": {}, "flat_subscriptions": {}}


def load_overrides(user_id: int) -> dict:
    """Read and validate the owner's `model_pricing` row; bad config is ignored."""
    try:
        from storage.service import user_preference as pref_service

        row = pref_service.get_preference(user_id, PRICING_PREFERENCE_KEY)
        if row is None or row.value is None:
            return _empty_overrides()
        return validate_overrides(row.value)
    except Exception as exc:  # noqa: BLE001 - bad config must never break usage writes
        logger.warning("model pricing overrides ignored: {}", exc)
        return _empty_overrides()


def _alias_instant(at) -> datetime | None:
    if at is None:
        return None
    if isinstance(at, datetime):
        return at if at.tzinfo is not None else at.replace(tzinfo=timezone.utc)
    if isinstance(at, str) and at:
        try:
            parsed = datetime.fromisoformat(at.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    return None


def _alias_window_match(windows, at: datetime) -> str | None:
    if not isinstance(windows, list):
        return None
    for window in windows:
        if not isinstance(window, dict):
            continue
        model = window.get("model")
        if not isinstance(model, str) or not model.strip():
            continue
        try:
            start = _parse_alias_bound(window.get("from"), "from")
            end = None
            if window.get("to") is not None:
                end = _parse_alias_bound(window.get("to"), "to")
        except ValueError:
            continue
        if at >= start and (end is None or at < end):
            return model.strip()
    return None


def _lowered_aliases(provider_aliases) -> dict:
    if not isinstance(provider_aliases, dict):
        return {}
    out = {}
    for key, canonical in provider_aliases.items():
        if not isinstance(key, str) or not key:
            continue
        if isinstance(canonical, str) and canonical:
            out[key.lower()] = canonical
        elif isinstance(canonical, list) and canonical:
            out[key.lower()] = canonical
    return out


def _provider_alias_for(base: str, slug: str | None, provider_aliases,
                        at: datetime | None = None) -> str | None:
    table = _lowered_aliases(provider_aliases)
    if not table:
        return None
    candidates = [base.lower()]
    if "/" in base:
        bare = base.rsplit("/", 1)[1]
        if bare:
            candidates.append(bare.lower())
    if slug:
        candidates.append(slug.lower())
    if at is not None:
        for candidate in candidates:
            entry = table.get(candidate)
            if isinstance(entry, list):
                matched = _alias_window_match(entry, at)
                if matched is not None:
                    return matched
    for candidate in candidates:
        entry = table.get(candidate)
        if isinstance(entry, str):
            return entry
    return None


def _configured_provider_price(provider_prices, source: str, model: str) -> dict | None:
    if not isinstance(provider_prices, dict):
        return None
    models = provider_prices.get(source)
    if not isinstance(models, dict):
        return None
    entry = models.get(model)
    if entry is None:
        lowered = model.lower()
        for key, value in models.items():
            if isinstance(key, str) and key.lower() == lowered:
                entry = value
                break
    if not isinstance(entry, dict):
        return None
    prices = {key: _per_token(entry.get(key)) for key in _PRICE_KEYS}
    if all(value is None for value in prices.values()):
        return None
    return prices


def provider_prices_for(source: str | None, model: str, provider_prices=None,
                        provider_aliases=None, at=None) -> dict | None:
    """The routed provider's per-token prices, or None for an unpriced route."""
    if not source or not model:
        return None
    canonical = canonical_usage_model(
        model, provider_aliases=provider_aliases, at=at)
    configured = _configured_provider_price(provider_prices, source, canonical)
    if configured is not None:
        return configured
    return PROVIDER_PRICES.get((source, canonical))


def _is_aiping_params(segment: str) -> bool:
    if not segment:
        return False
    return all(_AIPING_PARAM_RE.fullmatch(token) for token in segment.split(","))


def _aiping_routing_suffix_index(model: str) -> int | None:
    """The colon index of a trailing AI Ping routing suffix, or None.

    Only the documented sort methods and filter parameters match, so
    OpenRouter variant ids such as `:batch` and `:tee` stay as recorded.
    """
    index = model.find(":")
    if index <= 0:
        return None
    parts = model[index + 1:].lower().split(":")
    if len(parts) == 1:
        if parts[0] in AIPING_SORT_METHODS or _is_aiping_params(parts[0]):
            return index
        return None
    if (len(parts) == 2 and (not parts[0] or parts[0] in AIPING_SORT_METHODS)
            and _is_aiping_params(parts[1])):
        return index
    return None


def strip_routing_suffix(model: str) -> str:
    """Drop a trailing routing preset, OpenRouter suffix, or AI Ping suffix."""
    if not model:
        return model
    lowered = model.lower()
    marker_at = lowered.find(PRESET_MARKER)
    if marker_at > 0:
        return model[:marker_at]
    for suffix in ROUTING_SUFFIXES:
        if lowered.endswith(suffix) and len(model) > len(suffix):
            return model[:-len(suffix)]
    aiping_at = _aiping_routing_suffix_index(model)
    if aiping_at is not None:
        return model[:aiping_at]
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


def canonical_usage_model(model: str, aliases: dict | None = None,
                           provider_aliases: dict | None = None,
                           at=None) -> str:
    """The model id a usage row records.

    Routing preset/suffix first (`@preset/<slug>`, `:nitro` / `:floor` /
    `:online` / `:free`), then an owner-configured provider alias (matched on
    the full id, the vendor-less id, or the trailing slug of a Fireworks path,
    case-insensitively): a time-window list only when `at` (the request time)
    falls inside a window, then a static alias. Without `at` a window list
    never matches. Then the static provider-native alias (Baseten's or
    Fireworks' own id for a catalog model), then the catalog alias map, then
    the vendor prefix (`vendor/name` -> `name`). `:batch` / `:tee` keep their
    suffix. `*`, `unknown`, an id without `/`, and a `~` moving alias pass
    through.
    """
    if not isinstance(model, str) or not model:
        return model
    base = strip_routing_suffix(model)
    slug = fireworks_model_slug(base)
    configured = _provider_alias_for(base, slug, provider_aliases, _alias_instant(at))
    if configured is not None:
        base = configured
    else:
        base = PROVIDER_MODEL_ALIASES.get(base.lower(), base)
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
                      source: str | None = None,
                      provider_aliases: dict | None = None,
                      provider_prices: dict | None = None,
                      at=None) -> float | None:
    """Estimated USD for one request, or None when the model has no price.

    A NULL counter contributes nothing. The result is `estimated`, never a
    measured figure. `source` is the ledger pipe: a routed provider is priced
    from configured `model_pricing` prices, then built-in `PROVIDER_PRICES`,
    before the OpenRouter catalog, because the catalog price is the model list
    price, not the provider's fast-tier price.
    """
    prices = provider_prices_for(
        source, model, provider_prices=provider_prices,
        provider_aliases=provider_aliases, at=at,
    ) or prices_for(model, catalog)
    if prices is None:
        return None
    total = 0.0
    total += (input_tokens or 0) * (prices["prompt"] or 0.0)
    total += (output_tokens or 0) * (prices["completion"] or 0.0)
    total += (cache_read_tokens or 0) * (prices["cache_read"] or 0.0)
    total += (cache_write_tokens or 0) * (prices["cache_write"] or 0.0)
    return round(total, 10)
