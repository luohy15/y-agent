"""Creation-time automatic DeepSeek route selection (todo 4578).

Three routes share one policy row in ``user_preference`` key ``bot_auto_speed``:

- ``economy``: the normal default (official DeepSeek);
- ``speed``: every class not listed in ``nitro_for`` uses it while
  ``speed_when`` matches the clock (the DeepSeek peak by default);
- ``nitro``: the classes in ``nitro_for`` use it regardless of the clock.

The choice is made once, when a new chat row is created, from chat metadata
(role / skill / trace) plus the DeepSeek peak clock. The worker only runs the
bot stored on the chat. Deleting the policy row turns the feature off.
Everything here is pure except preference / bot / node reads, and no function
raises: a legacy, malformed or unavailable policy disables the feature.
"""

from datetime import datetime, timezone
from typing import Any, Dict, Mapping, Optional

from loguru import logger

from storage.service import bot_config as bot_service
from storage.service import user_preference as pref_service
from storage.service import vm_config as vm_service

POLICY_KEY = "bot_auto_speed"

CLASSES = ("manager", "interactive", "leader", "dev", "trace")
SPEED_WHENS = ("peak", "always", "off_peak")

# The pre-three-route row. It is not migrated: an old row means "off".
LEGACY_FIELDS = ("fast", "fast_for", "fast_when")

# DeepSeek official peak: 01:00-04:00 and 06:00-10:00 UTC, Mon-Fri. Beijing
# 09:00-12:00 and 14:00-18:00. Official pricing doubles here, so the speed
# route's premium is smallest; CN holidays are deliberately not modeled.
_PEAK_HOURS = ((1, 4), (6, 10))

# Relay pointer chains longer than this are treated as unrunnable.
_MAX_REF_DEPTH = 5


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


def chat_has_images(chat: Any) -> bool:
    """Whether the chat's first user message carries image paths.

    At creation the chat DTO already holds the resolved user message, so this
    needs no extra argument from the creation site. A plain dict probe that
    carries no messages answers False, which is the text-only default.
    """
    for message in _field(chat, "messages") or ():
        if _field(message, "images"):
            return True
    return False


def _warn(reason: str) -> None:
    logger.warning("auto-speed policy ignored: {}", reason)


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
        row = pref_service.get_preference(user_id, POLICY_KEY)
        if row is None or row.value is None:
            return None
        return _validate_policy(row.value)
    except Exception as exc:  # noqa: BLE001 - a bad policy must not fail a create
        _warn(f"cannot read preference: {type(exc).__name__}: {exc}")
        return None


def _time_matches(speed_when: str, now: datetime) -> bool:
    if speed_when == "always":
        return True
    if speed_when == "off_peak":
        return not is_official_peak(now)
    return is_official_peak(now)


def decide(user_id: int, chat: Any, now: Optional[datetime] = None,
           *, policy: Optional[Dict[str, Any]] = None,
           has_images: Optional[bool] = None) -> Optional[str]:
    """Return the route this chat takes: ``"speed"``, ``"nitro"`` or None.

    ``nitro_for`` classes skip the clock. An image-bearing creation also takes
    ``speed`` regardless of the clock, because the economy route is a backend
    that refuses image input. Every other class uses ``speed`` when
    ``speed_when`` matches the current instant and stays on ``economy``
    otherwise. One policy read unless the caller passes the loaded policy.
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
        if has_images is None:
            has_images = chat_has_images(chat)
        if has_images:
            return "speed"
        now = now if now is not None else datetime.now(timezone.utc)
        if _time_matches(policy["speed_when"], now):
            return "speed"
        return None
    except Exception as exc:  # noqa: BLE001 - decision must not fail a create
        _warn(f"decision failed: {type(exc).__name__}: {exc}")
        return None


def _node_auth_mode(user_id: int, execution_target: Optional[str]) -> str:
    """Auth mode of the chat's execution node; an absent mode reads as relay."""
    name = vm_service.normalize_node_name(execution_target)
    node = vm_service.get_config(user_id, name)
    if node is None or node.auth_mode not in ("relay", "subscription"):
        return "relay"
    return node.auth_mode


def _route_bot_config(user_id: int, name: str):
    """Resolve a policy route name to an enabled bot, following relay pointers.

    Returns None when the row is missing, disabled, or the chain is circular or
    deeper than ``_MAX_REF_DEPTH``: an unavailable route keeps the default bot.
    """
    visited = set()
    current = name
    for _ in range(_MAX_REF_DEPTH):
        config = bot_service.get_config(user_id, current)
        if config is None or not config.enabled:
            return None
        ref = getattr(config, "ref_bot_name", None)
        if not ref:
            return config
        if ref in visited:
            return None
        visited.add(ref)
        current = ref
    return None


def resolve_new_chat(user_id: int, chat: Any, *, explicit_bot: Optional[str] = None,
                     bot_tier: Optional[str] = None, effort: Optional[str] = None,
                     backend: Optional[str] = None,
                     now: Optional[datetime] = None,
                     has_images: Optional[bool] = None) -> Optional[Dict[str, Any]]:
    """One creation-time routing decision.

    Returns ``{bot, route, class, peak}`` or None for no override. An explicit
    bot that differs from this decision is a caller pin and wins; one that
    names the same bot (a dispatcher passing the resolver's own output) is the
    same auto route. An explicit tier, effort or backend always wins, as does
    a chat that already carries a bot or backend. Subscription nodes and
    unclassifiable chats never route. An image-bearing creation takes the
    speed route even off-peak (the economy backend refuses images). A missing
    policy, an unavailable route bot or any read failure is a fail-open None.
    """
    try:
        if bot_tier or effort or backend:
            return None
        if _field(chat, "bot_name") or _field(chat, "backend"):
            return None
        chat_class = classify_chat(chat)
        if chat_class is None:
            return None
        if _node_auth_mode(user_id, _field(chat, "execution_target")) != "relay":
            return None
        policy = load_policy(user_id)
        if not policy:
            return None
        now = now if now is not None else datetime.now(timezone.utc)
        route = decide(user_id, chat, now, policy=policy, has_images=has_images)
        if not route:
            return None
        config = _route_bot_config(user_id, policy[route])
        if config is None:
            logger.info(
                "auto-speed route {} bot {} is unavailable for user {}; keeping default",
                route, policy[route], user_id,
            )
            return None
        if explicit_bot and explicit_bot != config.name:
            return None
        decision = {
            "bot": config.name,
            "route": route,
            "class": chat_class,
            "peak": is_official_peak(now),
        }
        logger.info(
            "auto-speed chat={} class={} peak={} route={} bot={}",
            _field(chat, "id"), decision["class"], decision["peak"], route, decision["bot"],
        )
        return decision
    except Exception as exc:  # noqa: BLE001 - routing must not fail a create
        _warn(f"resolution failed: {type(exc).__name__}: {exc}")
        return None


def apply_to_new_chat(chat: Any, decision: Optional[Dict[str, Any]]) -> None:
    """Persist a routing decision on a new chat DTO; no-op without one.

    The drawn origin is the tier2 default, so recording the auto route as
    tier2 keeps it distinguishable from a user tier0 escalation.
    """
    if not decision:
        return
    chat.bot_name = decision["bot"]
    chat.tier = "tier2"
