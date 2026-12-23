"""Derived y-agent chat sessions and answered turns by assistant model."""

import json
from datetime import date, datetime, timedelta, timezone

from loguru import logger

from storage.repository import chat_model_activity as repo
from storage.service import model_pricing
from storage.service import user_preference as user_pref_service
from storage.util import _time_filter_tz, get_unix_timestamp, local_today


CHAT_MODEL_ALIASES = {
    "grok-4.6": "grok-4.6-build",
    "grok-4.7": "grok-4.7-build",
}
WATERMARK_KEY = "chat_model_activity_watermark"
COVERAGE_KEY = "chat_model_activity_coverage"
FACT_VERSION_KEY = "chat_model_activity_fact_version"
# Bumped when the folded fact shape changes. The first sync after a bump
# rebuilds every agy chat from its messages once, then stamps this version.
# Version 2 adds `requests` and the hourly bucket (todo 4483).
FACT_VERSION = 2
SYNC_OVERLAP_MS = 5 * 60 * 1000


def usage_model_id(chat_model: str, aliases: dict | None = None,
                   provider_aliases: dict | None = None, at=None) -> str:
    """The usage model id: static chat aliases, then the catalog canonicalizer."""
    resolved = CHAT_MODEL_ALIASES.get(chat_model, chat_model)
    return model_pricing.canonical_usage_model(
        resolved, aliases, provider_aliases, at=at)


def _message_time(message: dict, tz_name: str | None = None) -> datetime | None:
    """The message's local-timezone aware timestamp, or None when unusable."""
    local = None
    unix_timestamp = message.get("unix_timestamp")
    if unix_timestamp is not None:
        try:
            local = datetime.fromtimestamp(int(unix_timestamp) / 1000, _time_filter_tz(tz_name))
        except (TypeError, ValueError, OSError, OverflowError):
            local = None
    if local is None:
        timestamp = message.get("timestamp")
        if not isinstance(timestamp, str) or not timestamp:
            return None
        try:
            local = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        except ValueError:
            return None
        if local.tzinfo is None:
            local = local.replace(tzinfo=timezone.utc)
        local = local.astimezone(_time_filter_tz(tz_name))
    return local


def attribute_messages(messages: list[dict], tz_name: str | None = None,
                       aliases: dict | None = None,
                       provider_aliases: dict | None = None) -> list[dict]:
    """Fold one transcript into `(usage_date, usage_hour, model)` fact rows.

    Every attributed assistant message is one observed Request on its local
    output hour, whether it carries text or a tool call. A maximal run of
    consecutive user messages opens one pending prompt group; the first later
    attributed assistant message counts that group as one Turn. Tool and
    unattributed assistant messages neither open nor close the group. Because a
    Turn always coincides with one of its Requests, Requests >= Turns holds
    structurally (todo 4483).
    """
    facts: dict[tuple[date, int, str], dict] = {}
    pending_prompt = False
    in_user_run = False

    for message in messages:
        role = message.get("role")
        if role == "user":
            if not in_user_run:
                pending_prompt = True
                in_user_run = True
            continue

        if role != "assistant":
            continue

        model = message.get("model")
        attributed = isinstance(model, str) and bool(model.strip()) and model != "<synthetic>"
        if not attributed:
            continue
        when = _message_time(message, tz_name)
        if when is None:
            continue
        usage_date, usage_hour = when.date(), when.hour

        key = (usage_date, usage_hour,
               usage_model_id(model.strip(), aliases, provider_aliases, at=when))
        fact = facts.setdefault(key, {"turns": 0, "requests": 0})
        fact["requests"] += 1
        if pending_prompt:
            fact["turns"] += 1
            pending_prompt = False
        in_user_run = False

    return [
        {
            "usage_date": usage_date,
            "usage_hour": usage_hour,
            "model": model,
            "turns": fact["turns"],
            "requests": fact["requests"],
        }
        for (usage_date, usage_hour, model), fact in sorted(facts.items())
    ]


def _messages(json_content: str) -> list[dict]:
    try:
        payload = json.loads(json_content)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid chat json_content") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("messages"), list):
        raise ValueError("chat json_content has no messages list")
    return payload["messages"]


def recompute_for_chat(
    user_id: int,
    chat_id: str,
    json_content: str,
    *,
    tz_name: str | None = None,
    aliases: dict | None = None,
    provider_aliases: dict | None = None,
) -> int:
    rows = attribute_messages(_messages(json_content), tz_name, aliases, provider_aliases)
    return repo.recompute_for_chat(user_id, chat_id, rows)


def _watermark(user_id: int, preferences: dict | None = None) -> int:
    preference = (
        preferences.get(WATERMARK_KEY)
        if preferences is not None else user_pref_service.get_preference(user_id, WATERMARK_KEY)
    )
    value = preference.value if preference else None
    return int(value.get("updated_at_unix") or 0) if isinstance(value, dict) else 0


def _stored_fact_version(user_id: int, preferences: dict | None = None) -> int:
    preference = (
        preferences.get(FACT_VERSION_KEY)
        if preferences is not None else user_pref_service.get_preference(user_id, FACT_VERSION_KEY)
    )
    value = preference.value if preference else None
    return int(value.get("version") or 0) if isinstance(value, dict) else 0


def _aliases_getter(aliases: dict | None):
    """Resolve the catalog alias map on first use, not on every sync."""
    if aliases is not None:
        return lambda: aliases
    resolved: dict | None = None

    def get_aliases() -> dict:
        nonlocal resolved
        if resolved is None:
            from storage.service import model_request_usage

            resolved = model_request_usage.used_aliases()
        return resolved

    return get_aliases


def _recompute_if_stale(user_id: int, tz_name: str | None,
                        aliases_getter,
                        provider_aliases: dict | None,
                        *,
                        preferences: dict | None = None) -> dict:
    """Rebuild the agy chats once after a fact-shape change, then stamp it.

    Derived from stored messages, so the pass is idempotent; the version stamp
    keeps it to one bounded recompute per owner per bump (todo 4483).
    """
    stored = _stored_fact_version(user_id, preferences)
    if stored >= FACT_VERSION:
        return {"status": "current", "version": stored, "chats": 0, "rows": 0}
    result = repo.recompute_backend_chats(
        user_id,
        "agy",
        lambda json_content: attribute_messages(
            _messages(json_content), tz_name, aliases_getter(), provider_aliases),
    )
    user_pref_service.upsert_preference(
        user_id, FACT_VERSION_KEY, {"version": FACT_VERSION},
    )
    logger.info(
        "chat_model_activity: fact version {} -> {} recomputed {} agy chats",
        stored, FACT_VERSION, result["chats"],
    )
    return {"status": "recomputed", "version": FACT_VERSION, **result}


def sync(user_id: int, since_unix: int | None = None, tz_name: str | None = None,
         aliases: dict | None = None,
         provider_aliases: dict | None = None, *,
         sweep_orphans: bool = True,
         preferences: dict | None = None) -> dict:
    """Incrementally recompute changed chats, then sweep deleted-chat facts.

    A new installation starts from the current revision rather than treating an
    incidental oldest chat as complete history. Historical coverage is created
    only by the explicit backfill command. The HTTP path disables the orphan
    sweep because the scheduled worker owns it.
    """
    if provider_aliases is None:
        provider_aliases = model_pricing.load_overrides(user_id)["aliases"]
    get_aliases = _aliases_getter(aliases)
    fact_recompute = _recompute_if_stale(
        user_id, tz_name, get_aliases, provider_aliases,
        preferences=preferences,
    )
    through_unix = get_unix_timestamp()
    stored_watermark = _watermark(user_id, preferences)
    initialized = stored_watermark > 0 or since_unix is not None
    if since_unix is not None:
        scan_from = max(0, since_unix)
    elif stored_watermark:
        scan_from = max(0, stored_watermark - SYNC_OVERLAP_MS)
    else:
        scan_from = max(0, through_unix - SYNC_OVERLAP_MS)

    try:
        result = repo.recompute_updated_chats(
            user_id,
            scan_from,
            through_unix,
            lambda json_content: attribute_messages(
                _messages(json_content), tz_name, get_aliases(), provider_aliases),
            sweep_orphans=sweep_orphans,
        )
    except Exception as exc:
        logger.warning("chat_model_activity: incremental sync failed: {}", exc)
        raise

    return {
        "status": "ok",
        **result,
        "fact_recompute": fact_recompute,
        "initialized": initialized,
        "through_unix": through_unix,
    }


def backfill(
    user_id: int,
    from_date: date,
    to_date: date,
    *,
    tz_name: str | None = None,
    aliases: dict | None = None,
    provider_aliases: dict | None = None,
) -> dict:
    """Recompute every chat, retaining only facts in an inclusive date window."""
    if to_date < from_date:
        raise ValueError("to_date must be on or after from_date")
    if provider_aliases is None:
        provider_aliases = model_pricing.load_overrides(user_id)["aliases"]
    chats = 0
    rows = 0
    after_id = 0
    while batch := repo.list_chat_batch(user_id, after_id):
        for row_id, chat_id, json_content in batch:
            activity = [
                row for row in attribute_messages(
                    _messages(json_content), tz_name, aliases, provider_aliases)
                if from_date <= row["usage_date"] <= to_date
            ]
            rows += repo.recompute_for_chat(
                user_id,
                chat_id,
                activity,
                from_date=from_date,
                to_date=to_date,
            )
            chats += 1
            after_id = row_id
    deleted = repo.sweep_orphans(user_id)
    coverage_preference = user_pref_service.get_preference(user_id, COVERAGE_KEY)
    coverage_value = coverage_preference.value if coverage_preference else None
    existing_from = coverage_value.get("from_date") if isinstance(coverage_value, dict) else None
    coverage_from = min(existing_from, from_date.isoformat()) if existing_from else from_date.isoformat()
    user_pref_service.upsert_preference(
        user_id,
        COVERAGE_KEY,
        {"from_date": coverage_from},
    )
    return {
        "status": "ok",
        "from_date": from_date.isoformat(),
        "to_date": to_date.isoformat(),
        "chats": chats,
        "rows": rows,
        "deleted": deleted,
    }


def backfill_days(user_id: int, days: int, *, tz_name: str | None = None,
                  aliases: dict | None = None,
                  provider_aliases: dict | None = None) -> dict:
    if days < 1:
        raise ValueError("days must be at least 1")
    to_date = local_today(tz_name)
    return backfill(
        user_id,
        to_date - timedelta(days=days - 1),
        to_date,
        tz_name=tz_name,
        aliases=aliases,
        provider_aliases=provider_aliases,
    )


def aggregate(
    user_id: int,
    from_date: date | None,
    to_date: date | None,
) -> dict:
    if from_date is not None and to_date is not None and to_date < from_date:
        raise ValueError("to_date must be on or after from_date")
    result = repo.aggregate(user_id, from_date, to_date)
    coverage_preference = user_pref_service.get_preference(user_id, COVERAGE_KEY)
    coverage_value = coverage_preference.value if coverage_preference else None
    coverage_from = coverage_value.get("from_date") if isinstance(coverage_value, dict) else None
    return {**result, "coverage_from": coverage_from}
