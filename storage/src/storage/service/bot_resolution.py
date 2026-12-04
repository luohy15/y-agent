"""Bot resolution: advisory route policy for a new chat.

Three routes share one policy row in ``user_preference`` key ``bot_resolution``:

- ``economy``: the normal default (official DeepSeek);
- ``speed``: every class not listed in ``nitro_for`` uses it while
  ``speed_when`` matches the clock (the DeepSeek peak by default);
- ``nitro``: the classes in ``nitro_for`` use it regardless of the clock.

A new chat's bot is never chosen implicitly (todo 4588). A text creation keeps
the worker default; a dispatcher that wants the policy route runs ``y bot
resolve`` and passes the printed name as ``--bot``. Only the advisory preview
remains: ``resolve_new_chat`` backs ``y bot resolve`` and
``GET /api/chat/bot-resolution``. Creation sites call no resolution code.

Resolution always answers (todo 4593, contract V3): the policy route when one
applies, ``deepseek`` (the documented tier2 default) when the policy is absent
or malformed, when the route bot is missing, disabled or a pointer chain too
deep, or when the class is unclassifiable. ``None`` is the one permitted empty
answer, returned only when the execution node is a subscription node (its bots
are per-tier subscription maps, so a relay default is unrunnable) or when an
explicit tier / effort / backend or a stored bot wins.

The worker only runs the bot stored on the chat. Everything here is pure except
preference / bot / node reads, and no function raises: a legacy, malformed or
unavailable policy resolves to the default name.
"""

from datetime import datetime, timezone
from typing import Any, Dict, Mapping, Optional

from loguru import logger

from storage.service import bot_config as bot_service
from storage.service import user_preference as pref_service
from storage.service import vm_config as vm_service

POLICY_KEY = "bot_resolution"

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

# The documented tier2 default bot: what ``y bot resolve`` names when no policy
# route applies, so a dispatcher always has a concrete name to pass as --bot.
DEFAULT_BOT = "deepseek"

# Where a resolved name came from.
SOURCES = ("policy", "default", "none")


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


def _warn(reason: str) -> None:
    logger.warning("bot resolution policy ignored: {}", reason)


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
    """Read and validate the owner's policy; None means the policy is off."""
    try:
        row = pref_service.get_preference(user_id, POLICY_KEY)
        if row is None or row.value is None:
            return None
        return _validate_policy(row.value)
    except Exception as exc:  # noqa: BLE001 - a bad policy must not fail a preview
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
    """Return the recommendation: ``"speed"``, ``"nitro"`` or None.

    ``nitro_for`` classes skip the clock; every other class recommends
    ``speed`` when ``speed_when`` matches the current instant and nothing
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
        now = now if now is not None else datetime.now(timezone.utc)
        if _time_matches(policy["speed_when"], now):
            return "speed"
        return None
    except Exception as exc:  # noqa: BLE001 - decision must not fail a preview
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
    deeper than ``_MAX_REF_DEPTH``: an unavailable route names the default bot.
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
                     now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """The recommendation behind ``y bot resolve``; it always names a bot.

    Returns ``{bot, route, class, peak, source}``. ``source`` is ``policy`` for
    the policy route's bot, ``default`` for ``DEFAULT_BOT`` when no route
    applies (absent or malformed policy, no route at this instant,
    missing/disabled/too-deep route bot, unclassifiable class, or any read
    failure), and ``none`` for the empty answer. Explicit tier, effort or
    backend, a chat that already carries a bot or backend, and a subscription
    node (per-tier map bots, with no relay default to name) keep the empty
    answer ``None``. An explicit bot that differs from the policy route is a
    caller pin and keeps it; one that names the same bot (a dispatcher passing
    the resolver's own output) is that route. Creation sites never call this: a
    new chat that does not pass ``--bot`` keeps the worker default.
    """
    try:
        if bot_tier or effort or backend:
            return None
        if _field(chat, "bot_name") or _field(chat, "backend"):
            return None
        if _node_auth_mode(user_id, _field(chat, "execution_target")) != "relay":
            return None
        now = now if now is not None else datetime.now(timezone.utc)
        source, routed = _policy_route(user_id, chat, explicit_bot, now)
        if source == "none":
            return None
        if source == "policy":
            bot, route, chat_class = routed
        else:
            bot, route, chat_class = DEFAULT_BOT, None, classify_chat(chat)
        decision = {
            "bot": bot,
            "route": route,
            "class": chat_class,
            "peak": is_official_peak(now),
            "source": source,
        }
        logger.info(
            "bot resolution chat={} class={} peak={} route={} bot={} source={}",
            _field(chat, "id"), chat_class, decision["peak"], route, bot, source,
        )
        return decision
    except Exception as exc:  # noqa: BLE001 - resolution must not fail a preview
        _warn(f"resolution failed; naming default: {type(exc).__name__}: {exc}")
        return {
            "bot": DEFAULT_BOT,
            "route": None,
            "class": None,
            "peak": False,
            "source": "default",
        }


def _policy_route(user_id: int, chat: Any, explicit_bot: Optional[str],
                  now: datetime) -> tuple:
    """Apply the policy: (``policy``, (bot, route, class)) or a fallback source."""
    policy = load_policy(user_id)
    if not policy:
        return "default", None
    chat_class = classify_chat(chat)
    if chat_class is None:
        return "default", None
    route = decide(user_id, chat, now, policy=policy)
    if not route:
        return "default", None
    config = _route_bot_config(user_id, policy[route])
    if config is None:
        logger.info(
            "bot resolution route {} bot {} is unavailable for user {}; naming default",
            route, policy[route], user_id,
        )
        return "default", None
    if explicit_bot and explicit_bot != config.name:
        return "none", None
    return "policy", (config.name, route, chat_class)
