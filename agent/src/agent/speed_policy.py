"""Automatic DeepSeek official/fast selection for a new chat (todo 4578).

The choice is made once per chat, before the first launch, from chat metadata
(role / skill / trace) plus the DeepSeek peak clock. A policy row in
``user_preference`` key ``bot_auto_speed`` turns it on and tunes it; deleting
that row turns it off. Everything here is pure except one preference read, and
no function raises: a malformed policy disables the feature with one warning.
"""

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

logger = logging.getLogger(__name__)

POLICY_KEY = "bot_auto_speed"

CLASSES = ("manager", "interactive", "leader", "dev", "trace")
FAST_WHENS = ("peak", "always", "off_peak")

# A human is waiting on these, and their volume is tiny: when enabled in
# fast_for they are fast regardless of the time gate (design note).
CLOCK_EXEMPT_CLASSES = ("manager", "interactive")

# DeepSeek official peak: 01:00-04:00 and 06:00-10:00 UTC, Mon-Fri. Beijing
# 09:00-12:00 and 14:00-18:00. Official pricing doubles here, so the fast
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
    economy = value.get("economy")
    fast = value.get("fast")
    if not isinstance(economy, str) or not economy.strip():
        _warn("economy must be a nonempty bot name")
        return None
    if not isinstance(fast, str) or not fast.strip():
        _warn("fast must be a nonempty bot name")
        return None
    if economy == fast:
        _warn("economy and fast must name different bots")
        return None
    fast_for = value.get("fast_for")
    if not isinstance(fast_for, list) or not fast_for:
        _warn("fast_for must be a nonempty list of classes")
        return None
    if any(not isinstance(item, str) or item not in CLASSES for item in fast_for):
        _warn("fast_for has an unknown class")
        return None
    fast_when = value.get("fast_when")
    if fast_when not in FAST_WHENS:
        _warn("fast_when must be one of %s", ", ".join(FAST_WHENS))
        return None
    return {
        "economy": economy,
        "fast": fast,
        "fast_for": tuple(dict.fromkeys(fast_for)),
        "fast_when": fast_when,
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


def _time_matches(fast_when: str, now: datetime) -> bool:
    if fast_when == "always":
        return True
    if fast_when == "off_peak":
        return not is_official_peak(now)
    return is_official_peak(now)


def decide(user_id: int, chat: Any, pools: Dict[str, List[str]], now: Optional[datetime] = None,
           *, policy: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Return the fast bot name when this chat should use it, else None.

    ``pools`` is ``bot_tier_pools`` output: the economy bot must still be a
    tier2 member and the fast bot a tier0 member, so a renamed or disabled bot
    turns the feature off instead of pinning something unrunnable. The
    manager/interactive classes skip the time gate when enabled.
    """
    try:
        policy = policy if policy is not None else load_policy(user_id)
        if not policy:
            return None
        chat_class = classify_chat(chat)
        if chat_class is None or chat_class not in policy["fast_for"]:
            return None
        now = now if now is not None else datetime.now(timezone.utc)
        if chat_class not in CLOCK_EXEMPT_CLASSES and not _time_matches(policy["fast_when"], now):
            return None
        if policy["economy"] not in (pools or {}).get("tier2", []):
            _warn(f"economy bot {policy['economy']!r} is not a tier2 pool member")
            return None
        if policy["fast"] not in (pools or {}).get("tier0", []):
            _warn(f"fast bot {policy['fast']!r} is not a tier0 pool member")
            return None
        return policy["fast"]
    except Exception as exc:  # noqa: BLE001 - decision must not fail a launch
        _warn(f"decision failed: {type(exc).__name__}: {exc}")
        return None
