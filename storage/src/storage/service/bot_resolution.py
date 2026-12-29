"""Bot resolution: advisory bot policy for a new chat (todos 4594 / 4727).

The policy is three bots in one row in ``user_preference`` key
``bot_resolution``::

    {"default": "default", "fast": "fast", "slow": "slow"}

Routing is by the trace alone (todo 4727): every new chat on a trace whose open
todo carries ``urgent`` resolves to ``fast``, one carrying ``not-urgent``
resolves to ``slow``, and a trace with neither tag, an untraced chat, a closed
todo or an unreadable todo resolves to ``default``. Both tags are explicit
owner-vocabulary state the resolver reads from the todo, never a caller's
guess. The chat class (manager / leader / dev / interactive) is kept only as a
diagnostic value in ``--json``; it no longer picks a bot. There is no clock:
the answer is the same at any hour (the DeepSeek peak window and its
speed/nitro route split were deleted).

A new chat's bot is never chosen implicitly (todo 4588). A text creation keeps
the worker default; a dispatcher that wants the policy route runs ``y bot
resolve`` and passes the printed name as ``--bot``. Only the advisory preview
remains: ``resolve_new_chat`` backs ``y bot resolve`` and
``GET /api/chat/bot-resolution``. Creation sites call no resolution code.

Resolution always answers (todo 4593, contract V3): the policy bot when one
applies, ``DEFAULT_BOT`` (the global default bot name ``default``) when the policy is absent
or malformed, or when the selected bot is missing, disabled or a pointer chain
too deep. ``None`` is the one permitted empty answer, returned only when the
execution node is a subscription node (its bots are per-tier subscription maps,
so a relay default is unrunnable) or when an explicit tier / effort / backend or
a stored bot wins.

The worker only runs the bot stored on the chat. Everything here is pure except
preference / bot / node / todo reads, and no function raises: a legacy,
malformed or unavailable policy resolves to the default name, and an unreadable
trace todo reads as untagged.
"""

from typing import Any, Dict, Mapping, Optional

from loguru import logger

from storage.service import bot_config as bot_service
from storage.service import user_preference as pref_service
from storage.service import vm_config as vm_service
from storage.todo_sla import OPEN_STATUSES

POLICY_KEY = "bot_resolution"

# The three-key policy row, in the order ``y bot policy show`` prints it.
POLICY_KEYS = ("default", "fast", "slow")

CLASSES = ("manager", "interactive", "leader", "dev")

# Relay pointer chains longer than this are treated as unrunnable.
_MAX_REF_DEPTH = 5

# The global default bot name: what ``y bot resolve`` names when no policy bot
# applies, so a dispatcher always has a concrete name to pass as --bot.
DEFAULT_BOT = "default"

# Reserved owner-vocabulary tags on the trace's open todo. ``urgent`` selects
# the policy ``fast`` bot, ``not-urgent`` the ``slow`` one; ``urgent`` wins when
# a todo carries both.
URGENT_TAG = "urgent"
NOT_URGENT_TAG = "not-urgent"


def _field(chat: Any, name: str) -> Any:
    if isinstance(chat, Mapping):
        return chat.get(name)
    return getattr(chat, name, None)


def classify_chat(chat: Any) -> Optional[str]:
    """Return the diagnostic class of a chat, or None when it is not classifiable.

    Precedence: manager, leader, dev, interactive. Any other traced dispatch
    (skill workers, routines) is unclassifiable. Since todo 4727 the class is
    reported by ``--json`` only; it never selects a bot.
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
    if not role and not skill and not trace_id:
        return "interactive"
    return None


def _warn(reason: str) -> None:
    logger.warning("bot resolution policy ignored: {}", reason)


def _validate_policy(value: Any) -> Optional[Dict[str, str]]:
    """The three-key row, or None when it is not a valid 3-bot policy."""
    if not isinstance(value, dict):
        _warn("value is not a JSON object")
        return None
    if set(value) != set(POLICY_KEYS):
        _warn("policy must have exactly the keys default, fast and slow")
        return None
    for key in POLICY_KEYS:
        bot = value.get(key)
        if not isinstance(bot, str) or not bot.strip():
            _warn(f"{key} must be a nonempty bot name")
            return None
    if len({value[key] for key in POLICY_KEYS}) != len(POLICY_KEYS):
        _warn("default, fast and slow must name pairwise different bots")
        return None
    return {key: value[key] for key in POLICY_KEYS}


def load_policy(user_id: int) -> Optional[Dict[str, str]]:
    """Read and validate the owner's policy; None means the policy is off."""
    try:
        row = pref_service.get_preference(user_id, POLICY_KEY)
        if row is None or row.value is None:
            return None
        return _validate_policy(row.value)
    except Exception as exc:  # noqa: BLE001 - a bad policy must not fail a preview
        _warn(f"cannot read preference: {type(exc).__name__}: {exc}")
        return None


# The bot a routine's directly triggered chat is dispatched with (todo 4945):
# background scheduled work does not need a fast answer. The policy ``slow``
# bot wins when the policy is valid; otherwise this literal bot name.
ROUTINE_BOT_NAME = "slow"


def routine_bot_name(user_id: int, bot_name: Optional[str] = None) -> str:
    """The bot name a routine's directly triggered chat is dispatched with.

    A non-empty per-routine bot name wins (todo 5165); otherwise the policy
    ``slow`` bot, or the literal bot name when the policy is off.
    """
    if bot_name:
        return bot_name
    policy = load_policy(user_id)
    if policy is None:
        return ROUTINE_BOT_NAME
    return policy["slow"]


def trace_tag(user_id: int, trace_id: Optional[str]) -> Optional[str]:
    """The routing tag of the trace's todo: ``urgent``, ``not-urgent`` or None.

    Only an open todo (pending / active / awaiting) routes; ``urgent`` wins when
    a todo carries both tags. The todo read is imported lazily so this module
    stays out of the todo service import graph, and any read failure reads as
    untagged: the tags only ever move a chat to the fast or slow bot, so a
    failure must fail open to the default bot.
    """
    if not trace_id:
        return None
    try:
        from storage.service import todo as todo_service

        todo = todo_service.get_todo(user_id, str(trace_id))
    except Exception as exc:  # noqa: BLE001 - an unreadable trace is untagged
        _warn(f"cannot read trace todo {trace_id}: {type(exc).__name__}: {exc}")
        return None
    if todo is None or todo.status not in OPEN_STATUSES:
        return None
    tags = todo.tags or ()
    if URGENT_TAG in tags:
        return URGENT_TAG
    if NOT_URGENT_TAG in tags:
        return NOT_URGENT_TAG
    return None


def _pick(policy: Dict[str, str], tag: Optional[str]) -> tuple:
    """Apply the three-tier rule: urgent -> fast, not-urgent -> slow, else default."""
    if tag == URGENT_TAG:
        return "fast", policy["fast"]
    if tag == NOT_URGENT_TAG:
        return "slow", policy["slow"]
    return "default", policy["default"]


def _node_auth_mode(user_id: int, execution_target: Optional[str]) -> str:
    """Auth mode of the chat's execution node; an absent mode reads as relay."""
    name = vm_service.normalize_node_name(execution_target)
    node = vm_service.get_config(user_id, name)
    if node is None or node.auth_mode not in ("relay", "subscription"):
        return "relay"
    return node.auth_mode


def _route_bot_config(user_id: int, name: str):
    """Resolve a policy bot name to an enabled bot, following relay pointers.

    Returns None when the row is missing, disabled, or the chain is circular or
    deeper than ``_MAX_REF_DEPTH``: an unavailable bot names the default bot.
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


def _tag_known(user_id: int, tag: str) -> bool:
    from storage.repository.entity_tag import normalize_tags
    from storage.service import tag as tag_service

    canonical = normalize_tags([tag])[0]
    names = {row["tag"] for row in tag_service.list_vocabulary(user_id)}
    return canonical in names


def auto_routing_tag(user_id: int, tags: Any, priority: Optional[str]) -> Optional[str]:
    """The deterministic routing tag for a newly created or newly active todo.

    Only the two extremes are tagged: priority ``high`` returns ``urgent`` when
    the policy ``fast`` bot carries a healthy positive-weight subscription
    route, and priority ``low`` returns ``not-urgent`` when the policy ``slow``
    bot does. Priority ``medium`` / ``none`` / unset receives no tag and stays
    on ``default``. The tag must already be in the owner's vocabulary; a todo
    that already carries either routing tag is left alone. Missing
    prerequisites or any read failure skip tagging with a warning; this
    function never creates vocabulary and never raises.
    """
    try:
        from storage.repository.entity_tag import normalize_tags
        from storage.service.subscription_quota import has_healthy_subscription_route

        if set(normalize_tags(tags)) & {URGENT_TAG, NOT_URGENT_TAG}:
            return None
        priority_key = priority.strip().lower() if isinstance(priority, str) else None
        if priority_key == "high":
            tag, policy_key = URGENT_TAG, "fast"
        elif priority_key == "low":
            tag, policy_key = NOT_URGENT_TAG, "slow"
        else:
            return None
        policy = load_policy(user_id)
        if policy is None:
            return None
        name = policy[policy_key]
        config = _route_bot_config(user_id, name)
        if config is None:
            logger.info(
                "auto routing tag skipped: policy bot {} is unavailable for user {}",
                name, user_id,
            )
            return None
        if not has_healthy_subscription_route(user_id, config):
            logger.info(
                "auto routing tag skipped: no healthy positive-weight subscription route "
                "for user {} bot {}",
                user_id, config.name,
            )
            return None
        if not _tag_known(user_id, tag):
            logger.warning(
                "auto routing tag skipped: tag {} is not in vocabulary for user {}",
                tag, user_id,
            )
            return None
        return tag
    except Exception as exc:
        logger.warning(
            "auto routing tag skipped for user {}: {}: {}",
            user_id, type(exc).__name__, exc,
        )
        return None


def resolve_new_chat(user_id: int, chat: Any, *, explicit_bot: Optional[str] = None,
                     bot_tier: Optional[str] = None, effort: Optional[str] = None,
                     backend: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """The recommendation behind ``y bot resolve``; it always names a bot.

    Returns ``{bot, source, class, tag}``. ``source`` is ``policy`` for the bot
    the three-tier rule selects, ``default`` for ``DEFAULT_BOT`` when no policy
    bot applies (absent or malformed policy, or a missing/disabled/too-deep
    bot), and ``none`` for the empty answer. The rule reads only the trace
    (todo 4727): an open ``urgent`` todo routes every chat on that trace,
    including an unclassifiable one, to the policy ``fast`` bot; ``not-urgent``
    to ``slow``; no tag, no trace, a closed todo or an unreadable todo to
    ``default``. ``class`` keeps the classified value (null when
    unclassifiable) and ``tag`` the routing tag (null when untagged) for
    diagnostics only; neither picks the bot. Explicit tier, effort or backend,
    a chat that already carries a bot or backend, and a subscription node
    (per-tier map bots, with no relay default to name) keep the empty answer
    ``None``. An explicit bot that differs from the policy bot is a caller pin
    and keeps it; one that names the same bot (a dispatcher passing the
    resolver's own output) is the policy answer. Creation sites never call
    this: a new chat that does not pass ``--bot`` keeps the worker default.
    """
    try:
        if bot_tier or effort or backend:
            return None
        if _field(chat, "bot_name") or _field(chat, "backend"):
            return None
        if _node_auth_mode(user_id, _field(chat, "execution_target")) != "relay":
            return None
        chat_class = classify_chat(chat)
        tag = trace_tag(user_id, _field(chat, "trace_id"))
        tier, bot, source = "default", DEFAULT_BOT, "default"
        policy = load_policy(user_id)
        if policy is not None:
            tier, name = _pick(policy, tag)
            config = _route_bot_config(user_id, name)
            if config is None:
                logger.info(
                    "bot resolution policy bot {} is unavailable for user {}; naming default",
                    name, user_id,
                )
            elif explicit_bot and explicit_bot != config.name:
                return None
            else:
                bot, source = config.name, "policy"
        decision = {"bot": bot, "source": source, "class": chat_class, "tag": tag}
        logger.info(
            "bot resolution chat={} class={} tag={} tier={} bot={} source={}",
            _field(chat, "id"), chat_class, tag, tier, bot, source,
        )
        return decision
    except Exception as exc:  # noqa: BLE001 - resolution must not fail a preview
        _warn(f"resolution failed; naming default: {type(exc).__name__}: {exc}")
        return {"bot": DEFAULT_BOT, "source": "default", "class": None, "tag": None}
