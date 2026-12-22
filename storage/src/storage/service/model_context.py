"""Resolve a model's badge denominator and input modalities from the catalog table."""

from typing import Optional

import httpx

from storage.dto.bot import BotConfig, backend_entries_of
from storage.repository import bot_config as bot_repo
from storage.repository import model_context_window as window_repo
from storage.service.model_pricing import strip_routing_suffix


def normalize_model_name(model) -> Optional[str]:
    """Exact model id after stripping spaces and wrapping double quotes."""
    if not isinstance(model, str):
        return None
    name = model.strip().strip('"').strip()
    return name or None


def _lookup(model, getter):
    """Row value for a resolved model, trying the preset-stripped id first.

    A query error propagates. The caller keeps its stored value in that case.
    """
    name = normalize_model_name(model)
    if name is None:
        return None
    base = strip_routing_suffix(name)
    found = getter(base)
    if found is None and base != name:
        found = getter(name)
    return found


def get_context_window(model, user_id: Optional[int] = None, at=None) -> Optional[int]:
    """Window for a resolved model, or None when it has no row.

    An exact row (or its preset-stripped id) wins. With an owner `user_id`, a
    missing row is resolved through the owner's model aliases and compared
    with stored rows by canonical identity (routing suffix, preset and vendor
    prefix stripped), so a routed alias such as `deepseek-v4.1-flash` finds the
    row of its resolved model. No row, or conflicting rows, returns None.
    """
    if user_id is None:
        return _lookup(model, window_repo.get_by_model)
    name = normalize_model_name(model)
    if name is None:
        return None
    stored = window_repo.list_windows()
    found = _lookup(name, stored.get)
    if found is not None:
        return found
    from storage.service import model_pricing

    aliases = model_pricing.load_overrides(user_id)["aliases"]
    canonical = model_pricing.canonical_usage_model(
        name, provider_aliases=aliases, at=at)
    matches = {
        window for stored_model, window in stored.items()
        if model_pricing.canonical_usage_model(
            stored_model, provider_aliases=aliases, at=at) == canonical
    }
    return matches.pop() if len(matches) == 1 else None


def get_image_capable(model) -> bool:
    """Whether the model declares image input. Absent or NULL reads text-only."""
    found = _lookup(model, window_repo.get_modalities)
    modalities = {part.strip() for part in (found or "").split(",")}
    return "image" in modalities


def collect_models(configs: list[BotConfig]) -> list[str]:
    models = set()
    for config in configs:
        if config.enabled is False:
            continue
        for entry in backend_entries_of(config):
            name = normalize_model_name(entry.get("model") or config.model)
            if name:
                models.add(name)
    return sorted(models)


def _join_modalities(entry: dict) -> Optional[str]:
    """Comma-separated `input_modalities`, or None when the catalog omits them."""
    architecture = entry.get("architecture")
    if not isinstance(architecture, dict):
        return None
    declared = architecture.get("input_modalities")
    if not isinstance(declared, list):
        return None
    parts = [item.strip() for item in declared if isinstance(item, str) and item.strip()]
    return ",".join(parts) or None


def parse_catalog(payload: dict) -> dict[str, dict]:
    """Window and input modalities per OpenRouter catalog id.

    An entry without a positive integer context length is kept only when it
    declares modalities, so an existing row can still have those filled; a row
    itself is only inserted when the window is known.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("invalid OpenRouter catalog envelope")
    catalog = {}
    for entry in payload["data"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or not entry["id"]:
            raise ValueError("invalid OpenRouter catalog entry")
        provider = entry.get("top_provider")
        length = None
        for candidate in (entry.get("context_length"), provider.get("context_length") if isinstance(provider, dict) else None):
            if type(candidate) is int and candidate > 0:
                length = candidate
                break
        modalities = _join_modalities(entry)
        if length is not None or modalities is not None:
            catalog[entry["id"]] = {"context_window": length, "input_modalities": modalities}
    return catalog


def fetch_catalog() -> dict[str, dict]:
    response = httpx.get("https://openrouter.ai/api/v1/models", timeout=15)
    response.raise_for_status()
    return parse_catalog(response.json())


def match_catalog_id(model: str, catalog: dict) -> tuple[str | None, str]:
    model = strip_routing_suffix(model)
    if model in catalog:
        return model, "exact"
    matches = [key for key in catalog if key.endswith("/" + model) and ":" not in key and not key.startswith("~")]
    if len(matches) == 1:
        return matches[0], "suffix"
    return None, "ambiguous" if matches else "no_match"


def sync_missing_windows() -> dict:
    models = collect_models(bot_repo.list_all_configs())
    stored = window_repo.list_modalities()
    missing = sorted(set(models) - set(stored))
    # Existing rows written before todo 4590 have no modalities; the daily sync
    # fills them in place instead of asking for a manual backfill.
    unfilled = sorted(model for model in models if model in stored and stored[model] is None)
    catalog = fetch_catalog() if missing or unfilled else {}
    rows, absent = [], {}
    for model in missing:
        catalog_id, reason = match_catalog_id(model, catalog)
        entry = catalog.get(catalog_id) if catalog_id else None
        if entry is None:
            absent[model] = reason
        elif entry["context_window"] is None:
            absent[model] = "no_context_length"
        else:
            rows.append({
                "model": model,
                "context_window": entry["context_window"],
                "input_modalities": entry["input_modalities"],
                "note": f"openrouter:{catalog_id}",
            })
    fill = []
    for model in unfilled:
        catalog_id, _reason = match_catalog_id(model, catalog)
        entry = catalog.get(catalog_id) if catalog_id else None
        if entry is not None and entry["input_modalities"]:
            fill.append({"model": model, "input_modalities": entry["input_modalities"]})
    return {
        "models_checked": len(models),
        "inserted": window_repo.insert_missing(rows),
        "modalities_filled": window_repo.fill_missing_modalities(fill),
        "absent_from_catalog": absent,
    }
