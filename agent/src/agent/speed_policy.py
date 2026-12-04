"""Automatic DeepSeek route selection for a new chat (todo 4578).

Three routes share one policy row in ``user_preference`` key ``bot_auto_speed``:

- ``economy``: the normal default (official DeepSeek);
- ``speed``: every class not listed in ``nitro_for`` uses it while
  ``speed_when`` matches the clock (the DeepSeek peak by default);
- ``nitro``: the classes in ``nitro_for`` use it regardless of the clock.

The choice is made once per chat, before the first launch, from chat metadata
(role / skill / trace) plus the DeepSeek peak clock. Deleting the policy row
turns the feature off. Everything here is pure except one preference read, and
no function raises: a legacy or malformed policy disables the feature with one
warning.
"""

import logging
from datetime import datetime, timezone
from typing import Any, Dict, Mapping, Optional

logger = logging.getLogger(__name__)

POLICY_KEY = "bot_auto_speed"

CLASSES = ("manager", "interactive", "leader", "dev", "trace")
SPEED_WHENS = ("peak", "always", "off_peak")

# The pre-three-route row. It is not migrated: an old row means "off".
LEGACY_FIELDS = ("fast", "fast_for", "fast_when")

# DeepSeek official peak: 01:00-04:00 and 06:00-10:00 UTC, Mon-Fri. Beijing
# 09:00-12:00 and 14:00-18:00. Official pricing doubles here, so the speed
# route's premium is smallest; CN holidays are deliberately not modeled.
_PEAK_HOURS = ((1, 4), (6, 10))


def _field(chat: Any, name: str) -> Any:
    if isinstance(chat, Mapping):
        return chat.get(name)
    return getattr(chat, name, None)


def is_official_peak(ts_utc) -> bool:
    """Whether this instant is inside a DeepSeek official peak window."""
    if isinstance(ts_utc, (int, float)):
        ts_utc = datetime.fromtimestamp(ts_utc, tz=timezone.utc)
    if not isinstance(ts_utc, datetime):
        raise TypeError("is_official_peak expects a datetime or epoch seconds")
    if ts_utc.tzinfo is None:
        ts_utc = ts_utc.replace(tzinfo=timezone.utc)
    else:
        ts_utc = ts_utc.astimezone(timezone.utc)
    if ts_utc.weekday() >= 5:
        return False
    hour = ts_utc.hour
    return any(start <= hour < end for start, end in _PEAK_HOURS)


def classify_chat(chat: Any) -> Optional[str]:
    """Return the routing class of a chat, or None when it is not classifiable.

    Precedence: manager, leader, dev, trace, interactive. ``trace`` is the
    fallback for any other traced dispatch (skill workers, routines), because
    the user is waiting on that trace's report.
    """
    role = _field(chat, "role")
    skill = _field(chat, "skill")
    trace_id = _field(chat, "trace_id")
    if role == "manager":
        return "manager"
    if role == "leader":
        return "leader"
    if skill == "dev":
        return "dev"
    if trace_id:
        return "trace"
    if not role and not skill and not trace_id:
        return "interactive"
    return None


def eligible(chat: Any, *, explicit_bot: Optional[str] = None, bot_tier: Optional[str] = None,
             explicit_effort: Optional[str] = None, auth_mode: Optional[str] = "relay",
             inline: bool = False) -> bool:
    """Whether a chat may be auto-routed at all.

    Any caller choice wins: an explicit bot, tier or effort, or a chat that
    already has a stored bot or backend, is never auto-switched. Subscription
    auth and inline backends are out of scope.
    """
    if auth_mode not in (None, "", "relay"):
        return False
    if inline:
        return False
    if explicit_bot or bot_tier or explicit_effort:
        return False
    if _field(chat, "bot_name") or _field(chat, "backend"):
        return False
    return classify_chat(chat) is not None


def _warn(reason: str) -> None:
    logger.warning("auto-speed policy ignored: %s", reason)


def _validate_policy(value: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(value, dict):
        _warn("value is not a JSON object")
        return None
    if any(field in value for field in LEGACY_FIELDS):
        _warn("legacy fast/fast_for/fast_when schema is no longer supported")
        return None
    names = {}
    for route in ("economy", "speed", "nitro"):
        bot = value.get(route)
        if not isinstance(bot, str) or not bot.strip():
            _warn(f"{route} must be a nonempty bot name")
            return None
        names[route] = bot
    if len(set(names.values())) != len(names):
        _warn("economy, speed and nitro must name different bots")
        return None
    nitro_for = value.get("nitro_for")
    if not isinstance(nitro_for, list):
        _warn("nitro_for must be a list of classes")
        return None
    if any(not isinstance(item, str) or item not in CLASSES for item in nitro_for):
        _warn("nitro_for has an unknown class")
        return None
    speed_when = value.get("speed_when")
    if speed_when not in SPEED_WHENS:
        _warn(f"speed_when must be one of {', '.join(SPEED_WHENS)}")
        return None
    return {
        "economy": names["economy"],
        "speed": names["speed"],
        "nitro": names["nitro"],
        "speed_when": speed_when,
        "nitro_for": tuple(dict.fromkeys(nitro_for)),
    }


def load_policy(user_id: int) -> Optional[Dict[str, Any]]:
    """Read and validate the owner's policy; None means the feature is off."""
    try:
        from storage.service import user_preference as pref_service

        row = pref_service.get_preference(user_id, POLICY_KEY)
        if row is None or row.value is None:
            return None
        return _validate_policy(row.value)
    except Exception as exc:  # noqa: BLE001 - a bad policy must not fail a launch
        _warn(f"cannot read preference: {type(exc).__name__}: {exc}")
        return None


def _time_matches(speed_when: str, now: datetime) -> bool:
    if speed_when == "always":
        return True
    if speed_when == "off_peak":
        return not is_official_peak(now)
    return is_official_peak(now)


def decide(user_id: int, chat: Any, now: Optional[datetime] = None,
           *, policy: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Return the route this chat takes: ``"speed"``, ``"nitro"`` or None.

    ``nitro_for`` classes skip the clock; every other class uses ``speed`` when
    ``speed_when`` matches the current instant and stays on ``economy``
    otherwise. Availability is the caller's name-pin resolution, so no bot pool
    is read here. One policy read unless the caller passes the loaded policy.
    """
    try:
        policy = policy if policy is not None else load_policy(user_id)
        if not policy:
            return None
        chat_class = classify_chat(chat)
        if chat_class is None:
            return None
        if chat_class in policy["nitro_for"]:
            return "nitro"
        now = now if now is not None else datetime.now(timezone.utc)
        if _time_matches(policy["speed_when"], now):
            return "speed"
        return None
    except Exception as exc:  # noqa: BLE001 - decision must not fail a launch
        _warn(f"decision failed: {type(exc).__name__}: {exc}")
        return None
