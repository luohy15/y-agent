"""Run a single chat through the agent loop, writing messages to DB."""

import asyncio
import mimetypes
import os
import re
import threading
import time

from loguru import logger

from agent.telegram_delivery import send_telegram_photo_reference
from storage.dto.bot import provider_base_url, provider_pipe_of
from storage.service.llm_routing import (
    IMAGE_INPUT_PIPES,
    resolve_chat_provider,
    routed_entry,
    routes_of,
)
from storage.service.subscription_quota import (
    SUBSCRIPTION_PROVIDERS,
    excluded_providers_for_bot,
    subscription_providers_of,
)
from storage.entity.dto import BotConfig, Message, trailing_user_messages
from storage.dto.chat import validate_launch_env
from storage.repository.chat import is_general_manager
from storage.service import chat as chat_service
from storage.service import entry_chat
from storage.service.user_preference import (
    DEFAULT_LANGUAGE,
    normalize_language,
    resolve_trace_language,
)

import agent.config as agent_config
from agent.codex import CODEX_APP_SERVER_HARNESS


# Roles an inline (non-agentic) backend accepts in its request body.
INLINE_ALLOWED_ROLES = {"system", "user", "assistant"}

# Fixed built-in tool subset for the `claude -p` launch.
# ToolSearch prevents a deferred placeholder that OpenRouter rejects with 400.
CLAUDE_TOOLS_ALLOWLIST = "Bash,Edit,Glob,Grep,Read,Skill,TodoWrite,ToolSearch,Write"

ARTIFACT_FENCE_RE = re.compile(
    r"```(?P<lang>mermaid|vega-lite|artifact-svg)[^\n`]*\n.*?```",
    re.IGNORECASE | re.DOTALL,
)
ARTIFACT_PLACEHOLDERS = {
    "mermaid": "[diagram]",
    "vega-lite": "[chart]",
    "artifact-svg": "[svg]",
}


REASONING_EFFORT_LEVELS = {"low", "medium", "high", "xhigh", "max"}
CODEX_REASONING_EFFORT_LEVELS = {"low", "medium", "high", "xhigh"}
AGY_REASONING_EFFORT_LEVELS = {"low", "medium", "high", "xhigh"}
DSH_REASONING_EFFORT_LEVELS = {"low", "medium", "high", "xhigh", "max"}
SUPPORTED_REASONING_EFFORT_BACKENDS = agent_config.SUPPORTED_REASONING_EFFORT_BACKENDS


def explicit_launch_effort(messages) -> str | None:
    """Newest explicit effort among this launch's inputs, or None.

    Does not look at older turns and does not check the backend. Invalid text
    still raises: an explicit value is never dropped silently.
    """
    reasoning_effort = None
    for msg in messages:
        if getattr(msg, "reasoning_effort", None) is not None:
            reasoning_effort = str(msg.reasoning_effort).lower()
    if reasoning_effort is None:
        return None
    if reasoning_effort not in REASONING_EFFORT_LEVELS:
        raise ValueError(f"Unsupported reasoning effort '{reasoning_effort}'; expected low, medium, high, xhigh, or max")
    return reasoning_effort


def resolve_reasoning_effort(messages, backend: str) -> str | None:
    """Resolve and validate the newest explicit effort among these messages."""
    reasoning_effort = explicit_launch_effort(messages)
    if reasoning_effort is None:
        return None
    if backend not in SUPPORTED_REASONING_EFFORT_BACKENDS:
        raise ValueError(f"reasoning_effort is only supported for claude_code, codex, agy, dsh, or pi, not {backend}")
    if backend == "codex" and reasoning_effort not in CODEX_REASONING_EFFORT_LEVELS:
        raise ValueError(
            f"Codex does not support reasoning_effort '{reasoning_effort}'; expected low, medium, high, or xhigh"
        )
    if backend == "agy" and reasoning_effort not in AGY_REASONING_EFFORT_LEVELS:
        raise ValueError(
            f"agy does not support reasoning_effort '{reasoning_effort}'; expected low, medium, high, or xhigh"
        )
    if backend == "dsh" and reasoning_effort not in DSH_REASONING_EFFORT_LEVELS:
        raise ValueError(
            f"dsh does not support reasoning_effort '{reasoning_effort}'; expected low, medium, high, xhigh, or max"
        )
    return reasoning_effort


def select_run_inputs(messages, continuation_from_id=None, handled_input_ids=None) -> list:
    """The user messages this run is being started to answer, in stored order.

    Default (a fresh turn): every trailing user message, so anything a previous
    turn left unanswered at the tail is folded in.

    Continuation (`continuation_from_id` set): every unanswered user message
    from the previous run's first input onward, *including* ones that already
    have assistant or tool output after them. The incident shape is
    `initial user, late user, old assistant`, which a trailing-suffix scan
    misses entirely. Selection is re-evaluated here, against the chat as loaded
    at launch, so a message accepted between the closeout decision and this
    launch is picked up too instead of being treated as pre-existing.
    """
    if not continuation_from_id:
        return list(trailing_user_messages(messages))
    handled = set(handled_input_ids or ())
    start = next((i for i, m in enumerate(messages) if m.id == continuation_from_id), None)
    if start is None:
        return list(trailing_user_messages(messages))
    return [m for m in messages[start:]
            if m.role == "user" and m.id and m.id not in handled]


def _provider_tried_with(tried, provider) -> list:
    """This turn's tried provider names, normalized and deduplicated."""
    result = []
    for item in list(tried or ()):
        name = item.strip().lower() if isinstance(item, str) else ""
        if name and name not in result:
            result.append(name)
    name = provider.strip().lower() if isinstance(provider, str) else ""
    if name and name not in result:
        result.append(name)
    return result


def dispatch_from_chat(messages) -> str | None:
    """The `from_chat` of the newest dispatch prefix in these messages (todo 4810)."""
    for message in reversed(messages or []):
        if getattr(message, "role", None) != "user":
            continue
        content = getattr(message, "content", None)
        if not isinstance(content, str):
            continue
        first_line = content.split("\n", 1)[0]
        if not first_line.startswith("[trace:"):
            continue
        match = re.search(r"(?:^|\s)from_chat:([^\s\]]+)", first_line)
        return match.group(1) if match else None
    return None


AGENTS_VIEW_DEFAULT = "/Users/roy/luohy15/.agents-view"


def _agents_root() -> str:
    """Absolute kernel reference root on the execution node (todo 4820).

    `Y_AGENTS_ROOT` (the deployment overlay's canonical path) wins, else the
    workspace's `.agents`; a local process without a workspace falls back to
    `/Users/roy/luohy15/.agents`. Never emit `~` to a model or node: its
    expansion differs between the Linux agent host and a Mac node.
    """
    root = (os.environ.get("Y_AGENTS_ROOT") or "").strip()
    if root:
        return root
    workspace = (os.environ.get("Y_AGENT_WORKSPACE") or "").strip()
    if workspace:
        return os.path.join(workspace, ".agents")
    return "/Users/roy/luohy15/.agents"


def _agents_view_root() -> str:
    """Absolute combined agents view root (todo 4836).

    The view carries the composed `AGENTS.md` and the kernel plus user zone
    `skills/` links; `compose-zones` builds it. `Y_AGENTS_VIEW` or
    `AGENTS_VIEW` overrides the deployment default.
    """
    for name in ("Y_AGENTS_VIEW", "AGENTS_VIEW"):
        root = (os.environ.get(name) or "").strip()
        if root:
            return root
    return AGENTS_VIEW_DEFAULT


def with_codex_skill_preamble(prompt: str, skill: str = None, resume: bool = False) -> str:
    """Fresh Codex launches have no native skill flag. A resume keeps the thread's prompt."""
    if skill and not resume:
        return (
            "IMPORTANT: Before doing anything else, read "
            f"{os.path.join(_agents_view_root(), 'skills', skill, 'SKILL.md')} and follow it.\n\n{prompt}"
        )
    return prompt


def codex_resume_thread(stored_backend, external_id, work_dir_matches: bool):
    """Thread id to resume, or None. A foreign backend raises and does not clear the id."""
    if stored_backend and stored_backend != "codex":
        raise agent_config.BackendMismatchError(chat_backend=stored_backend, other_backend="codex")
    if external_id and work_dir_matches:
        return external_id
    return None


def render_file_references(paths) -> str:
    """One text line per stored file. Empty input is an empty string.

    Files stay text. They are not image content blocks: a PDF or other
    non-image would be mislabeled by the image path.
    """
    lines = []
    for path in paths or []:
        name = os.path.basename(path) or str(path)
        mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
        lines.append(f"[attached file] {name} ({mime}) at {path}")
    return "\n".join(lines)


IMAGE_ONLY_PROMPT = "The user sent an image with no text. Look at the attached image(s) and respond."


def _prompt_from_inputs(selected) -> tuple[str, list]:
    """Concatenated text plus merged image paths for one launch prompt."""
    texts = []
    images = []
    files = []
    for msg in selected:
        content = msg.content if isinstance(msg.content, str) else str(msg.content)
        if content:
            texts.append(content)
        images.extend(msg.images or [])
        files.extend(getattr(msg, "files", None) or [])
    text = "\n\n".join(texts)
    refs = render_file_references(files)
    if refs:
        text = f"{text}\n\n{refs}" if text else refs
    if not text and images:
        text = IMAGE_ONLY_PROMPT
    return text, images


def require_launch_input(params, chat_id: str) -> None:
    """Refuse a launch with neither prompt text nor images."""
    if not params.get("prompt") and not params.get("images"):
        raise ValueError(f"No user message or image found in chat {chat_id}")


def message_callback(chat_id: str, message: Message, user_id: int = None):
    logger.info("Event: role={} tool={} content_length={}", message.role, message.tool, len(message.content) if message.content else 0)
    chat_service.append_message_sync(chat_id, message, user_id=user_id)


def strip_artifact_fences_for_telegram(text: str) -> str:
    """Replace web-only artifact fences with compact Telegram placeholders."""
    if not text:
        return text

    def replacement(match):
        lang = match.group("lang").lower()
        return ARTIFACT_PLACEHOLDERS.get(lang, "[artifact]")

    return ARTIFACT_FENCE_RE.sub(replacement, text)


def check_interrupted(chat_id: str) -> bool:
    c = chat_service.get_chat_by_id_sync(chat_id)
    return c.interrupted if c else False


def make_steer_checker(chat_id: str, initial_message_ids: set, previously_consumed: set = None):
    """Create a function that checks for new user messages (steer) in the chat.

    Returns list of (text, id, images) tuples for messages added after the worker started.
    previously_consumed: steer IDs already sent by a previous Lambda, to avoid duplicates.

    A message is claimed (added to `consumed`) as soon as it's discovered, to
    prevent two concurrent callers (the poll loop and a turn-end drain) from
    both picking it up. Claiming is not the same as delivery: the returned
    `check` function exposes an `unclaim(msg_id)` attribute that a caller
    should invoke if it learns delivery actually failed, so the message stays
    available for the next mechanism to pick up (see plan-2662-steer-race.md).
    """
    consumed = set(previously_consumed) if previously_consumed else set()
    lock = threading.Lock()

    def check():
        chat = chat_service.get_chat_by_id_sync(chat_id)
        if not chat:
            return []
        steer_messages = []
        with lock:
            for msg in chat.messages:
                if msg.role == "user" and msg.id not in initial_message_ids and msg.id not in consumed:
                    consumed.add(msg.id)
                    content = msg.content if isinstance(msg.content, str) else str(msg.content)
                    refs = render_file_references(getattr(msg, "files", None) or [])
                    if refs:
                        content = f"{content}\n\n{refs}" if content else refs
                    steer_messages.append((content, msg.id, list(msg.images or [])))
        return steer_messages

    def unclaim(msg_id):
        with lock:
            consumed.discard(msg_id)

    check.unclaim = unclaim
    return check



def _run_post_hooks(chat, user_id: int, post_hooks: list, trace_id: str = None) -> None:
    """Execute post-completion hooks."""
    for hook in post_hooks:
        hook_type = hook.get("type")
        try:
            if hook_type == "save_plan_to_todo":
                _hook_save_plan_to_todo(chat, hook, user_id)
            else:
                logger.warning("Unknown post_hook type: {}", hook_type)
        except Exception as e:
            logger.exception("Post hook {} failed: {}", hook_type, e)



def _hook_save_plan_to_todo(chat, hook: dict, user_id: int) -> None:
    """Extract plan file path from last assistant message and save to todo progress."""
    from storage.service import todo as todo_service
    todo_id = hook.get("todo_id")
    if not todo_id:
        return

    plan_path = None
    for msg in reversed(chat.messages):
        if msg.role == "assistant":
            content = msg.content if isinstance(msg.content, str) else ""
            paths = re.findall(r'(/[^\s\n`"\']+\.md)', content)
            if paths:
                plan_path = paths[-1]
            break

    if plan_path:
        todo_service.update_todo(user_id, todo_id, progress=plan_path)
        logger.info("save_plan_to_todo: saved plan path {} to todo {}", plan_path, todo_id)


def _resolve_telegram_target(chat, user_id: int):
    """Resolve Telegram target for a chat. Returns (bot_token, tg_chat_id) or None.

    Only the general Manager (the owner's DM) is eligible for automatic
    session-reply delivery. Module Managers, non-manager named sessions and
    anonymous chats never route here; their detail surface is web, not Telegram.
    """
    from storage.service import gateway as gateway_service
    from storage.service.telegram import resolve_target

    if not is_general_manager(chat):
        return None
    if not gateway_service.allows_auto_telegram(user_id):
        return None
    return resolve_target(user_id, role=chat.role)


_send_telegram_photo_reference = send_telegram_photo_reference


def _append_delivered_images(msg, image_paths: list[str]) -> bool:
    existing = list(msg.telegram_delivered_images or [])
    seen = set(existing)
    changed = False
    for image_path in image_paths:
        if image_path in seen:
            continue
        existing.append(image_path)
        seen.add(image_path)
        changed = True
    if changed:
        msg.telegram_delivered_images = existing
    return changed


def _consolidate_turn_images(chat) -> bool:
    """Move current-turn assistant images onto the turn result message."""
    turn_messages = []
    for msg in reversed(chat.messages):
        if msg.role == "user":
            break
        if msg.role == "assistant":
            turn_messages.append(msg)
    if not turn_messages:
        return False

    turn_messages.reverse()
    aggregated = []
    seen = set()
    has_images = False
    for msg in turn_messages:
        for image_path in list(msg.images or []):
            has_images = True
            if image_path in seen:
                continue
            seen.add(image_path)
            aggregated.append(image_path)

    if not has_images:
        return False

    result_msg = None
    for msg in reversed(turn_messages):
        if isinstance(msg.content, str) and msg.content.strip():
            result_msg = msg
            break
    if result_msg is None:
        result_msg = turn_messages[-1]

    mutated = False
    for msg in turn_messages:
        if msg is result_msg:
            continue
        if msg.images:
            msg.images = []
            mutated = True

    if list(result_msg.images or []) != aggregated:
        result_msg.images = aggregated
        mutated = True

    return mutated


def manager_delivery_plan(role, source) -> tuple[bool, bool]:
    """Return gateway (mirror, reply) flags; WeChat-origin replies use only the outbox.

    Manager-to-manager handoffs (`source=handoff`) are internal messages and
    never mirror or reply to IM, even when the target is the general Manager.
    Entry-origin messages were already mirrored to the channel by the entry
    chat send path, so they reply but never mirror a second time.
    """
    if role != "manager" or source == "handoff":
        return False, False
    if source == "entry":
        return False, True
    return source not in ("wechat", "telegram"), source != "wechat"


def _send_manager_text(user_id, text, kind):
    from storage.service import gateway

    result = gateway.send(user_id, text, message_type=f"manager_{kind}")
    if result.ok:
        logger.info("manager {} accepted via {}", kind, result.channel)
    else:
        logger.warning("manager {} gateway send failed for user {}", kind, user_id)


def _send_manager_user_message(chat, user_id, vm_name, work_dir):
    from storage.repository.user import get_user_by_id

    msg = next((msg for msg in reversed(chat.messages) if msg.role == "user"), None)
    if not msg or not is_general_manager(chat) or not manager_delivery_plan(chat.role, msg.source)[0]:
        return
    text = msg.content.strip() if isinstance(msg.content, str) else ""
    if text:
        if not text.startswith('[trace:'):
            user = get_user_by_id(user_id)
            display_name = (user.username or user.email.split('@')[0]) if user else 'unknown'
            text = f"{display_name}: {text}"
        _send_manager_text(user_id, text, "mirror")

    if msg.images and (target := _resolve_telegram_target(chat, user_id)):
        vm_config = agent_config.resolve_vm_config(user_id, vm_name, work_dir=work_dir)
        for image_path in msg.images:
            try:
                sent = _send_telegram_photo_reference(*target, image_path, vm_config=vm_config)
            except Exception:
                logger.exception("manager user mirror image failed: {}", image_path)
                sent = False
            entry_chat.record_outbound_sync(
                user_id,
                content="",
                images=[image_path],
                source="session",
                delivery=entry_chat.delivery_payload(
                    "sent" if sent else "failed",
                    failure_reason=None if sent else "telegram_photo_failed",
                    delivered_at_unix=int(time.time() * 1000) if sent else None,
                ),
            )


def _deliver_manager_reply(chat, user_id: int, vm_config=None, ssh_client=None) -> bool:
    from storage.service.wechat import enqueue_reply

    user_msg = next((msg for msg in reversed(chat.messages) if msg.role == "user"), None)
    if not user_msg or not is_general_manager(chat):
        return False
    if not manager_delivery_plan(chat.role, user_msg.source)[1]:
        enqueue_reply(chat, user_id)
        return False

    reply_text = None
    images = []
    target_message = None
    for msg in reversed(chat.messages):
        if msg.role == "user":
            break
        if msg.role != "assistant":
            continue
        if isinstance(msg.content, str) and msg.content.strip():
            reply_text = msg.content.strip()
            images = list(msg.images or [])
            target_message = msg
            break

    if not reply_text:
        for msg in reversed(chat.messages):
            if msg.role == "user":
                break
            if msg.role == "assistant":
                images = list(msg.images or [])
                if images:
                    target_message = msg
                    break

    if reply_text:
        _send_manager_text(user_id, strip_artifact_fences_for_telegram(reply_text), "reply")
    if images:
        delivered = set(target_message.telegram_delivered_images or [])
        images = [image_path for image_path in images if image_path not in delivered]

    if images and (target := _resolve_telegram_target(chat, user_id)):
        delivered_now = []
        for image_path in images:
            try:
                sent = _send_telegram_photo_reference(
                    *target, image_path, vm_config=vm_config, ssh_client=ssh_client,
                )
            except Exception:
                logger.exception("manager reply image failed: {}", image_path)
                sent = False
            entry_chat.record_outbound_sync(
                user_id,
                content="",
                images=[image_path],
                source="session",
                delivery=entry_chat.delivery_payload(
                    "sent" if sent else "failed",
                    failure_reason=None if sent else "telegram_photo_failed",
                    delivered_at_unix=int(time.time() * 1000) if sent else None,
                ),
            )
            if sent:
                delivered_now.append(image_path)
        return _append_delivered_images(target_message, delivered_now)
    return False


def _build_inline_messages(chat) -> list[dict]:
    messages = []
    for msg in chat.messages:
        if msg.role not in INLINE_ALLOWED_ROLES:
            continue
        if not isinstance(msg.content, str):
            continue
        content = msg.content.strip()
        if not content:
            continue
        messages.append({"role": msg.role, "content": content})
    return messages


def _inline_runner(backend: str):
    """Return the inline (non-agentic) runner for a backend value, or None.

    Imports stay lazy so a claude_code turn never pulls an HTTP backend in.
    """
    if not backend:
        return None
    if backend == "perplexity":
        from agent.perplexity import run_perplexity
        return run_perplexity
    if backend == "openai":
        from agent.openai_chat import run_openai
        return run_openai
    if backend.startswith("xai_"):
        from agent.xai_search import SEARCH_TOOLS, run_xai_search
        if backend in SEARCH_TOOLS:
            return run_xai_search
    return None


def _inline_model(backend: str, bot_config) -> str:
    """The model id an inline runner resolves for this bot (todo 4570)."""
    try:
        if backend == "perplexity":
            from agent.perplexity import resolve_model
        elif backend == "openai":
            from agent.openai_chat import resolve_model
        else:
            from agent.xai_search import resolve_model
        return resolve_model(getattr(bot_config, "model", None))
    except Exception:
        return (getattr(bot_config, "model", None) or "").strip()


def _record_inline_ledger(user_id: int, chat_id: str, backend: str, bot_config,
                          result, duration_ms: int, started_at: float | None = None) -> None:
    """Write one request-ledger row for an inline call. Never raises.

    The inline runners return their provider `usage` dict; the ledger records
    it as `basis=local_http`. A missing usage dict still leaves a row so the
    call is visible with NULL counters. `started_at` is the call's wall-clock
    start (epoch seconds), which becomes the row's `occurred_at`.
    """
    try:
        import uuid

        from storage.service import chat_model_activity as activity
        from storage.service import model_request_usage as ledger

        usage = result.get("usage") if isinstance(result, dict) else None
        usage = usage if isinstance(usage, dict) else {}
        model = _inline_model(backend, bot_config)
        request_id = f"inline-{chat_id}-{uuid.uuid4().hex}"
        ledger.record_inline(
            user_id, chat_id, backend, model, usage, duration_ms,
            request_id=request_id, started_at=started_at,
        )
        counters = ledger.inline_counters(usage)
        prompt = activity.prompt_of(counters)
        observed = any(value is not None for value in counters.values())
        occurred = ledger.inline_occurred_at(started_at)
        activity.record_turn(
            user_id, chat_id, "",
            turns=1,
            cumulative_delta=counters,
            prompts=[prompt] if prompt is not None else None,
            latest=counters if observed else None,
            latest_observed_at=occurred,
            latest_request_id=request_id,
        )
        activity.sync_request_aggregates(user_id, chat_id, "")
    except Exception as exc:  # noqa: BLE001 - usage must not fail the turn
        logger.warning("inline usage write failed: chat_id={} error={}", chat_id, type(exc).__name__)


async def _run_inline(chat, chat_id: str, user_id: int, bot_config, backend: str,
                      post_hooks: list = None, trace_id: str = None,
                      role: str = None) -> None:
    """Run one turn on an inline backend and close the chat out.

    perplexity, openai and the xai_* search backends differ only in the
    callable, so message shaping, the running flag, manager reply delivery and the
    post-hooks live here once.
    """
    from storage.repository import chat as chat_repo

    run_backend = _inline_runner(backend)
    if not run_backend:
        raise ValueError(f"No inline runner for backend '{backend}'")

    messages = _build_inline_messages(chat)
    if not messages or messages[-1]["role"] != "user":
        logger.error("No latest user message found for inline backend {} chat {}", backend, chat_id)
        chat.running = False
        await chat_repo.save_chat_by_id(chat)
        return

    error_message = None
    try:
        started = time.monotonic()
        started_at = time.time()
        result = await run_backend(
            messages,
            bot_config,
            lambda msg: message_callback(chat_id, msg),
            chat_id=chat_id,
            trace_id=trace_id,
            role=role,
        )
        _record_inline_ledger(user_id, chat_id, backend, bot_config, result,
                              int((time.monotonic() - started) * 1000),
                              started_at=started_at)
    except Exception as e:
        # run_chat's handler only appends its error message while the chat is
        # still running, and the clause below clears that flag first, so an
        # inline failure has to record its own message or the turn ends with no
        # assistant reply at all (a --wait caller just blocks until timeout).
        from storage.util import generate_message_id, get_unix_timestamp, get_utc_iso8601_timestamp
        logger.exception("Inline backend {} failed for chat {}: {}", backend, chat_id, e)
        error_message = Message(
            id=generate_message_id(),
            role="assistant",
            content=f"Backend call failed: {type(e).__name__}: {str(e)}",
            timestamp=get_utc_iso8601_timestamp(),
            unix_timestamp=get_unix_timestamp(),
        )
        raise
    finally:
        fresh = await chat_service.get_chat_by_id(chat_id)
        if fresh:
            fresh.running = False
            if error_message is not None:
                fresh.messages.append(error_message)
            await chat_repo.save_chat_by_id(fresh)

    fresh = await chat_service.get_chat_by_id(chat_id)
    if not fresh:
        return

    if not fresh.interrupted:
        try:
            if _deliver_manager_reply(fresh, user_id):
                await chat_repo.save_chat_by_id(fresh)
        except Exception as e:
            logger.exception("manager reply failed: {}", e)

        if post_hooks:
            _run_post_hooks(fresh, user_id, post_hooks, trace_id=trace_id)


def _launch_auth_mode(user_id: int, chat, backend: str = None) -> str | None:
    if _inline_runner(backend):
        return None
    from agent.chat_target import layout
    return layout(user_id, getattr(chat, "execution_target", None)).auth_mode or "relay"


def _resolve_rebot_target(user_id: int, bot_name: str, tier: str, chat_id: str, current_bot: str,
                          auth_mode: str = "relay", effort: str = None):
    """Resolve a mid-chat bot change, or None when the request cannot be honored.

    Only an affirmative pin counts as a re-bot. resolve_bot_config never fails a
    request: an unknown name, a disabled bot, or a name outside the requested
    tier all fall back to the tier2 pool, and that bot is claude_code too, so
    the caller's backend check would pass and the chat would be moved onto a bot
    nobody asked for. Resolving the pin on its own keeps "honored"
    distinguishable from "fell back". Subscription pins are the exception:
    an eligible pin excluded by its tier filter uses the tier2 subscription
    fallback, while auth ineligibility and explicit effort failures abort.

    A raising pin (a broken alias chain) is swallowed here rather than left to
    run_chat's outer handler: that handler's hand-built fallback config carries
    no model and no credentials, so the turn would run degraded. Returning None
    instead sends the caller down the ordinary sticky path, which re-resolves
    the chat's own bot with its real config.
    """
    try:
        requested = agent_config.resolve_pinned_bot_config(user_id, bot_name, tier=tier, auth_mode=auth_mode)
        if requested is None and tier and auth_mode == "subscription":
            # An eligible pin outside its requested tier loses the pin, not
            # its auth eligibility. Use the same tier2 fallback as a fresh run.
            requested = agent_config.resolve_bot_config(
                user_id, bot_name, tier=tier, effort=effort, auth_mode=auth_mode,
            )
    except (agent_config.BotAuthModeError, agent_config.EffortCapabilityError):
        raise
    except Exception as e:
        logger.warning(
            "Ignoring bot_name change for chat {}: resolving requested={} raised {}: {}; keeping existing={}",
            chat_id, bot_name, type(e).__name__, e, current_bot,
        )
        return None
    if not requested:
        logger.warning(
            "Ignoring bot_name change for chat {}: requested={} (tier={}) is not a runnable bot "
            "(unknown, disabled, or outside that tier); keeping existing={}",
            chat_id, bot_name, tier, current_bot,
        )
    return requested


def _declared_efforts(bot_config) -> list:
    from storage.dto.bot import effective_effort_levels
    return effective_effort_levels(bot_config)


def _launch_error_text(exc: Exception) -> str:
    """User-facing text for a launch that never spawned.

    Typed preflight/staging failures name their phase and the retry action;
    the command and stderr stay in the log (todo 4529). Everything else keeps
    the generic type-plus-message rendering.
    """
    from agent.detach import LaunchPreflightError
    from agent.mcp.staging import StagingUnavailable

    if isinstance(exc, LaunchPreflightError):
        return (
            f"Backend launch failed during preflight ({exc.phase}). "
            "Nothing was started; retry the session."
        )
    if isinstance(exc, StagingUnavailable):
        return (
            "Backend launch failed: MCP private staging unavailable. "
            "Nothing was started; retry the session."
        )
    return f"Backend launch failed: {type(exc).__name__}: {exc}"


def _abort_unlaunched(chat, chat_id: str, user_id: int, exc: Exception) -> None:
    """Stop a run that never spawned. Routing is left as it was."""
    from storage.repository import chat as chat_repo
    from storage.util import generate_message_id, get_utc_iso8601_timestamp, get_unix_timestamp
    error_text = _launch_error_text(exc)

    def fail_launch(current):
        if current.running and current.run_seq == chat.run_seq:
            current.running = False
            current.messages.append(Message(
                id=generate_message_id(), role="assistant", content=error_text,
                timestamp=get_utc_iso8601_timestamp(), unix_timestamp=get_unix_timestamp(),
            ))

    chat_repo.mutate_chat_locked(chat_id, fail_launch, user_id=user_id)


def _resolved_tier(bot_config, bot_tier, auth_mode):
    """Tier recorded for routing. Automatic routes are already pinned on the chat."""
    return agent_config.served_tier(bot_config, bot_tier, auth_mode=auth_mode)


async def run_chat(user_id: int, chat_id: str, bot_name: str = None, bot_tier: str = None, vm_name: str = None, work_dir: str = None, post_hooks: list = None, trace_id: str = None, role: str = None, skill: str = None, resume_5xx_retries: int = 0, run_seq: int = None, continuation_from_id: str = None, handled_input_ids=None, codex_refusal_retries: int = 0, continuation_prompt: str = None, provider_failover_tried=None) -> str:
    """Execute a chat round. Inline backends run in-process; claude_code, codex, pi, agy and dsh detach to tmux.

    bot_name, user_id, vm_name, work_dir, and post_hooks are passed from the queue message.
    The launch backend is chat.backend, or the resolved bot's preferred backend when
    the chat has none yet. A queued backend override is not accepted.

    `run_seq` is the reservation this entry is claiming (see
    `chat_repo.claim_chat_run_status`): a second delivery of the same
    reservation is dropped when its backend launch is already registered, or it
    recovers a stale pre-launch claim when the previous worker died before
    registering a detached process. `continuation_from_id` /
    `handled_input_ids` scope the prompt when a closeout relaunched this run to
    answer input the previous one did not. `continuation_prompt` replaces the
    stored user prompt for an internal provider-failover continuation with no
    new visible chat message; `provider_failover_tried` carries the turn's
    tried provider chain to the next process record.
    """
    logger.info("run_chat start chat_id={} bot_name={} user_id={} vm_name={} work_dir={} post_hooks={}", chat_id, bot_name, user_id, vm_name, work_dir, post_hooks)

    from storage.repository import chat as chat_repo
    from worker.process_manager import get_process

    # Claim the reservation before touching anything: an unclaimed duplicate
    # must not even re-persist routing identity.
    claim_status, expected_run_seq = chat_repo.claim_chat_run_status(
        user_id, chat_id, run_seq
    )
    if claim_status == "stale":
        logger.info(
            "run_chat skipped chat_id={}: run_seq={} reservation is stale",
            chat_id, run_seq,
        )
        return "done"
    if claim_status in ("in_progress", "stale_claim"):
        try:
            proc = get_process(chat_id)
        except Exception as e:
            logger.warning(
                "run_chat deferred chat_id={}: process lookup failed error={}",
                chat_id, type(e).__name__,
            )
            return "retry"
        if proc and proc.get("run_seq") == expected_run_seq:
            logger.info(
                "run_chat skipped chat_id={}: run_seq={} launch already registered",
                chat_id, expected_run_seq,
            )
            return "done"
        if claim_status == "in_progress":
            logger.info(
                "run_chat deferred chat_id={}: run_seq={} claim in progress",
                chat_id, expected_run_seq,
            )
            return "retry"
        if not chat_repo.reclaim_chat_run(user_id, chat_id, expected_run_seq):
            logger.info(
                "run_chat deferred chat_id={}: run_seq={} claim changed during recovery",
                chat_id, expected_run_seq,
            )
            return "retry"
        logger.warning(
            "run_chat recovered stale claim chat_id={}: run_seq={}",
            chat_id, expected_run_seq,
        )
    elif claim_status != "claimed":
        logger.warning(
            "run_chat deferred chat_id={}: unknown claim status={}",
            chat_id, claim_status,
        )
        return "retry"
    run_seq = expected_run_seq

    # Load chat from DB (with user_id access check)
    chat = await chat_service.get_chat(user_id, chat_id)
    if not chat:
        logger.error("Chat {} not found", chat_id)
        return "done"

    receipt = chat.closeout_receipt or {}
    if receipt.get("run_seq") == run_seq and receipt.get("pending_ids"):
        continuation_from_id = receipt["pending_ids"][0]
        handled_input_ids = receipt.get("handled_ids", [])
        resume_5xx_retries = receipt.get("resume_5xx_retries", 0)
        post_hooks = receipt.get("post_hooks")
        if isinstance(post_hooks, str):
            import json
            post_hooks = json.loads(post_hooks)

    # Fallback: read trace_id from chat if not passed via queue
    if not trace_id and chat.trace_id:
        trace_id = chat.trace_id
        logger.info("Using trace_id from chat: {}", trace_id)

    # Persist trace context on the chat. Root-role chats (today: 'manager')
    # deliberately don't carry a trace_id: a root is a long-lived inbox that
    # participates in many traces over its lifetime, so binding it to a single
    # trace would be wrong. The data model has one trace_id column per chat, so
    # we just skip persisting on root and let trace context flow through the
    # per-message metadata instead. A proper many-to-many chat↔trace table is
    # the right long-term shape but is deferred (see plan-1876 §4).
    chat, _ = chat_repo.accept_or_start_chat(
        user_id, chat_id, trace_id=trace_id, role=role, skill=skill,
    )
    role = chat.role
    skill = chat_service.canonical_skill_name(chat.skill)
    if chat.interrupted:
        chat_repo.mutate_chat_locked(
            chat_id, lambda current: setattr(current, "running", False)
            if current.run_seq == chat.run_seq and current.interrupted else None,
            user_id=user_id,
        )
        return "done"

    try:
        _send_manager_user_message(chat, user_id, vm_name, work_dir)
    except Exception as e:
        logger.exception("manager user mirror failed: {}", e)

    # A chat is not sticky to its bot: a bot change requested mid-conversation is
    # honored when the request resolves to a runnable bot on the same backend.
    # For claude_code the model and the relay credentials are per-invocation, so
    # the existing session (chat.external_id) resumes fine under a different
    # --model / relay key (smoke-tested in todo 2930). Two things are refused,
    # both by keeping the chat's own bot: a cross-backend change (the inline
    # backends have no session at all, so an agentic chat moved onto one would
    # strand its session), and a request that does not resolve
    # (see _resolve_rebot_target). Refusing keeps the chat's bot. The
    # continuation resolver below still refuses to launch that bot when it is
    # no longer on the stored backend.
    explicit_bot = bot_name
    try:
        prospective = chat.backend
        if not prospective and (bot_name or chat.bot_name):
            try:
                pinned = agent_config.resolve_pinned_bot_config(user_id, bot_name or chat.bot_name)
                prospective = agent_config.preferred_backend(pinned) if pinned else None
            except Exception as exc:
                logger.warning("Cannot inspect pinned backend for chat {}: {}", chat_id, exc)
        auth_mode = _launch_auth_mode(user_id, chat, prospective)
    except Exception as exc:
        _abort_unlaunched(chat, chat_id, user_id, exc)
        raise

    repooled = False
    rebot = bool(chat.bot_name and bot_name and bot_name != chat.bot_name)
    if chat.bot_name and not rebot:
        bot_name = chat.bot_name
        logger.info("Using bot_name from chat: {}", bot_name)

    # Effort is taken from this launch's inputs, not the whole history, and is
    # gated before routing is persisted. A failure here must not become the
    # synthetic fallback bot.
    selected_inputs = select_run_inputs(list(chat.messages), continuation_from_id, handled_input_ids)
    try:
        explicit_effort = explicit_launch_effort(selected_inputs)
    except ValueError as exc:
        _abort_unlaunched(chat, chat_id, user_id, exc)
        raise

    # Guard bot resolution: a bad bot field/column (e.g. a new column not yet
    # migrated) must not crash the core chat chain. On any failure, fall back to
    # a hand-built default bot so the conversation keeps running. Explicit effort,
    # an auth-mode miss, a cross-backend continuation, and a missing per-user
    # relay credential fail the launch instead of running on a bot that was not
    # asked for.
    from storage.crypto.tenant import TenantCryptoError

    try:
        if rebot:
            requested = _resolve_rebot_target(
                user_id, bot_name, bot_tier, chat_id, chat.bot_name,
                auth_mode=auth_mode, effort=explicit_effort,
            )
            if requested and explicit_effort and explicit_effort not in _declared_efforts(requested):
                raise agent_config.EffortCapabilityError(explicit_effort, requested.name)
            requested_names = agent_config.entry_names(requested) if requested else []
            if not requested:
                if explicit_effort:
                    raise agent_config.EffortCapabilityError(explicit_effort, bot_name)
                rebot = False
            elif chat.backend and chat.backend not in requested_names:
                logger.warning(
                    "Refusing cross-backend bot change for chat {}: existing={} backend={} requested={} backends={}",
                    chat_id, chat.bot_name, chat.backend, bot_name, requested_names,
                )
                rebot = False
            else:
                bot_config = requested
                logger.info(
                    "Re-botting chat {}: {} -> {} (backends {})",
                    chat_id, chat.bot_name, requested.name, requested_names,
                )
            if not rebot:
                bot_name = chat.bot_name
        if not rebot:
            if auth_mode == "subscription" and chat.bot_name and not explicit_bot:
                sticky = agent_config.resolve_pinned_bot_config(user_id, chat.bot_name)
                if sticky is None or not agent_config.bot_supports_auth_mode(sticky, auth_mode):
                    bot_name = None
                    repooled = True
            if chat.backend and bot_name and not chat.bot_name:
                # A creation-time -b alias is not in the universe; resolve it to
                # its target so the pinned backend runs the bot the caller named.
                pinned_target = agent_config.resolve_pinned_bot_config(
                    user_id, bot_name, auth_mode=auth_mode,
                )
                if pinned_target is not None:
                    bot_name = pinned_target.name
            if chat.backend:
                bot_config = agent_config.resolve_continuation_bot_config(
                    user_id, chat_id, chat_backend=chat.backend, bot_name=bot_name,
                    tier=bot_tier, effort=explicit_effort, auth_mode=auth_mode,
                )
            else:
                bot_config = agent_config.resolve_bot_config(
                    user_id, bot_name, tier=bot_tier,
                    effort=explicit_effort, auth_mode=auth_mode,
                )
        entry = agent_config.launch_entry(chat.backend, bot_config)
        launch = entry["backend"]
        if auth_mode == "subscription":
            if chat.backend and chat.backend != "claude_code":
                raise agent_config.BotAuthModeError(
                    f"subscription auth runs claude_code only, not {launch}"
                )
            entry = agent_config.launch_entry("claude_code", bot_config)
            launch = entry["backend"]
        if explicit_effort:
            resolve_reasoning_effort(selected_inputs, launch)
        entry = agent_config.launch_entry(launch, bot_config)
        launch = entry["backend"]
    except Exception as e:
        if explicit_effort or isinstance(e, (
            agent_config.BotAuthModeError,
            agent_config.BackendMismatchError,
            TenantCryptoError,
        )):
            _abort_unlaunched(chat, chat_id, user_id, e)
            raise
        # The fallback config below is synthetic, so it must never be persisted
        # as an accepted re-bot, no matter what later edits raise inside the try.
        rebot = False
        repooled = False
        fallback_backend = chat.backend or "claude_code"
        logger.exception(
            "Bot resolve failed for chat {} (user_id={} bot_name={} backend={}); "
            "falling back to default bot backend={}: {}",
            chat_id, user_id, bot_name, chat.backend, fallback_backend, e,
        )
        bot_config = BotConfig(name=bot_name or fallback_backend, backend=fallback_backend)
        entry = agent_config.launch_entry(chat.backend, bot_config)
        launch = entry["backend"]
    if chat.backend:
        logger.info("Using backend from chat: {}", chat.backend)
    resolved_tier = _resolved_tier(bot_config, bot_tier, auth_mode)
    logger.info("Resolved bot config: name={} backend={} model={} tier={}", bot_config.name, bot_config.backend or bot_config.api_type, bot_config.model, resolved_tier)

    from storage.service.resume_gate import (
        AGENTIC_BACKENDS, decision_clock, effective_limit, limit_bounds, policy_refusal,
        resolve_measurement,
    )
    measurement = None
    current_limit = None
    pending_limit = None
    if chat.backend in AGENTIC_BACKENDS and chat.external_id:
        pending_ids = [message.id for message in selected_inputs if getattr(message, "id", None)]
        boundary_reliable = all(getattr(message, "id", None) for message in selected_inputs)
        current_limit, _pending_limit = limit_bounds(user_id, chat)
        if rebot or repooled:
            pending_limit = effective_limit(bot_config)
        applicable = current_limit is not None or pending_limit is not None
        measurement = resolve_measurement(
            user_id, chat, pending_input_ids=pending_ids, limit_applicable=applicable,
            boundary_reliable=boundary_reliable, now=decision_clock(),
        )
        # This clock, not the measurement clock above, decides the age. It is
        # still before routing is persisted, and it keeps the original bot.
        refusal = policy_refusal(
            user_id, chat, measurement, current_limit, pending_limit, now=decision_clock(),
        )
    else:
        refusal = None
    if refusal:
        error = RuntimeError(f"chat_read_only:{refusal.reason}: {refusal}")
        _abort_unlaunched(chat, chat_id, user_id, error)
        raise error

    # Routing is computed here but not written yet. The detached path has one
    # more age check after work-dir resolution, and a refusal there must leave
    # the original bot and tier in place. The handoff reads this chat object.
    next_backend = launch
    next_bot = bot_config.name if (not chat.bot_name or rebot or repooled) else chat.bot_name
    next_tier = resolved_tier if (not chat.tier or rebot or repooled) else chat.tier
    try:
        resolve_reasoning_effort(selected_inputs, next_backend)
        if _inline_runner(next_backend):
            chat, _ = _persist_routing(chat_id, user_id, next_backend, next_bot, next_tier)
            await _run_inline(chat, chat_id, user_id, bot_config, next_backend,
                              post_hooks=post_hooks, trace_id=trace_id, role=role)
            return "done"
        await _start_detached(chat, chat_id, user_id, bot_config,
                               vm_name=vm_name, work_dir=work_dir,
                               post_hooks=post_hooks, trace_id=trace_id, role=role,
                               resume_5xx_retries=resume_5xx_retries,
                               continuation_from_id=continuation_from_id,
                               handled_input_ids=handled_input_ids,
                               measurement=measurement,
                               current_limit=current_limit, pending_limit=pending_limit,
                               next_backend=next_backend, next_bot=next_bot, next_tier=next_tier,
                               entry=entry,
                               codex_refusal_retries=codex_refusal_retries,
                               continuation_prompt=continuation_prompt,
                               provider_failover_tried=provider_failover_tried)
        return "detached"
    except Exception as e:
        logger.exception("Detached backend launch failed for chat {}: {}", chat_id, e)
        # Same renderer as the earlier pre-spawn aborts, so a typed preflight
        # failure names its phase instead of a raw SSH error (todo 4529).
        _abort_unlaunched(chat, chat_id, user_id, e)
        raise



# Relay credentials. Subscription mode removes every one of these and unsets
# them in the remote shell so a stale tmux environment cannot keep the relay.
_RELAY_AUTH_KEYS = (
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_API_KEY",
    "_CLAUDE_CODE_ASSUME_FIRST_PARTY_BASE_URL",
)


def _apply_auth_mode(env: dict, auth_mode: str | None) -> tuple[dict, list]:
    """Return the launch env and the names the remote shell must unset.

    NULL and ``relay`` keep the env (today's relay injection). ``subscription``,
    and any other value, drops the four relay keys and names them for an
    explicit ``unset``, so an unexpected mode never ships relay credentials.
    The input dict is not mutated.
    """
    if auth_mode in (None, "", "relay"):
        return env, []
    cleaned = {key: value for key, value in env.items() if key not in _RELAY_AUTH_KEYS}
    return cleaned, list(_RELAY_AUTH_KEYS)


def _entry_model(entry, bot_config) -> str | None:
    raw = (entry or {}).get("model") or (getattr(bot_config, "model", None) or "")
    model = raw.strip('"').strip() if raw else None
    return model or None


def _entry_api_key(entry, bot_config) -> str | None:
    """The routed key when the entry carries one, else the bot row's key."""
    raw = (entry or {}).get("api_key") or (getattr(bot_config, "api_key", None) or "")
    return raw.strip() or None


def _build_claude_code_params(chat, chat_id: str, user_id: int, bot_config, vm_name: str = None,
                              work_dir: str = None, trace_id: str = None, role: str = None,
                              continuation_from_id: str = None,
                              handled_input_ids=None, measurement=None,
                              current_limit=None, pending_limit=None,
                              limits_from_launch: bool = False, entry: dict = None,
                              from_chat: str = None, continuation_prompt: str = None) -> dict:
    """Extract prompt, build cmd/env/cwd for claude-code. Returns dict with all params needed to run."""
    messages = list(chat.messages)

    selected_inputs = select_run_inputs(messages, continuation_from_id, handled_input_ids)
    if continuation_prompt is not None:
        user_prompt, user_images = continuation_prompt, []
    else:
        user_prompt, user_images = _prompt_from_inputs(selected_inputs)
    if from_chat is None:
        from_chat = dispatch_from_chat(messages)
    reasoning_effort = resolve_reasoning_effort(selected_inputs, "claude_code")

    from agent.chat_target import layout
    node = layout(user_id, getattr(chat, "execution_target", None))
    last_message_id = messages[-1].id if messages else None
    cwd = work_dir or node.work_dir or os.path.expanduser(os.environ.get("VM_WORK_DIR_CLI") or os.getcwd())
    model = _entry_model(entry, bot_config)

    # Build session_id / resume
    session_id = chat.external_id
    resume = bool(session_id) and chat.work_dir == cwd
    if resume:
        from storage.service.resume_gate import (
            decision_clock, effective_limit, limit_bounds, policy_refusal, resolve_measurement,
        )

        if not limits_from_launch:
            current_limit, _ignored = limit_bounds(user_id, chat)
            supplied = effective_limit(bot_config)
            if bot_config is not None and bot_config.name != chat.bot_name:
                pending_limit = supplied
        if measurement is None:
            measurement = resolve_measurement(
                user_id, chat,
                pending_input_ids=[message.id for message in selected_inputs if message.id],
                limit_applicable=current_limit is not None or pending_limit is not None,
                boundary_reliable=all(message.id for message in selected_inputs),
                now=decision_clock(),
            )
        refusal = policy_refusal(
            user_id, chat, measurement, current_limit, pending_limit, now=decision_clock(),
        )
        if refusal:
            raise RuntimeError(f"chat_read_only:{refusal.reason}: {refusal}")

    # Build cmd
    if resume and session_id:
        cmd = ["claude", "-p", "--output-format", "stream-json", "--verbose", "-r", session_id, "--permission-mode", "bypassPermissions", "--tools", CLAUDE_TOOLS_ALLOWLIST, "--strict-mcp-config"]
    else:
        cmd = ["claude", "-p", "--output-format", "stream-json", "--verbose", "--permission-mode", "bypassPermissions", "--tools", CLAUDE_TOOLS_ALLOWLIST, "--strict-mcp-config"]
        session_id = None

    if model:
        cmd.extend(["--model", model])
    if reasoning_effort:
        cmd.extend(["--effort", reasoning_effort])
    skill = chat_service.canonical_skill_name(chat.skill)
    if skill and not resume:
        cmd.extend(["--append-system-prompt", f"IMPORTANT: Before doing anything else, you MUST use the Skill tool to load the '{skill}' skill."])

    # Build env
    api_base_url = provider_base_url(
        (entry or {}).get("base_url") or bot_config.base_url, "claude_code", bot_config.api_key,
    ) or None
    api_key = _entry_api_key(entry, bot_config)
    env = {
        **validate_launch_env(getattr(chat, "launch_env", None), strict=False),
        **_workspace_env(),
        "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
        # Agent shells report local time. Bare `date` is Hangzhou, not UTC.
        "TZ": os.getenv("Y_AGENT_TIMEZONE") or "Asia/Shanghai",
        # Global override so bot model config stays a plain model id (no [1m]
        # suffix): Claude Code only fills in this window for model ids it has
        # no registry entry for, so known Claude models are unaffected.
        "CLAUDE_CODE_MAX_CONTEXT_TOKENS": "1000000",
    }
    if api_base_url:
        env["ANTHROPIC_BASE_URL"] = api_base_url
        # Relay hosts are treated as third-party by the Claude Code CLI,
        # capping natively-1M models (e.g. fable) at a 200k context window.
        # This escape hatch restores the 1M window.
        env["_CLAUDE_CODE_ASSUME_FIRST_PARTY_BASE_URL"] = "1"
        pipe = provider_pipe_of(api_base_url, api_key)
        if pipe in ("openrouter", "fireworks", "baseten", "vercel", "aiping"):
            # These providers cache a prompt prefix only when it is byte-stable
            # across turns. Claude Code's attribution block carries a per-turn
            # nonce in system[0], and its own session header is not the sticky
            # key. Drop the block and give the provider the per-chat key (todo
            # 4585, x-session-affinity for the routed providers in 4727,
            # Vercel AI Gateway in 4897, and aiping in 4929).
            env["CLAUDE_CODE_ATTRIBUTION_HEADER"] = "0"
            if chat_id:
                custom_headers = env.get("ANTHROPIC_CUSTOM_HEADERS")
                header = "x-session-id" if pipe == "openrouter" else "x-session-affinity"
                sticky_header = f"{header}: {chat_id}"
                env["ANTHROPIC_CUSTOM_HEADERS"] = (
                    f"{custom_headers}\n{sticky_header}" if custom_headers else sticky_header
                )
        if pipe in ("vercel", "aiping"):
            # Vercel Token Pass covers featured models only, and aiping serves
            # third-party models; either way a non-empty ANTHROPIC_API_KEY
            # would outrank ANTHROPIC_AUTH_TOKEN. Pin every Claude Code model
            # slot to the route model so no fallback Claude model reaches the
            # gateway (todos 4897, 4929).
            env["ANTHROPIC_API_KEY"] = ""
            if model:
                for key in (
                    "ANTHROPIC_MODEL",
                    "ANTHROPIC_DEFAULT_OPUS_MODEL",
                    "ANTHROPIC_DEFAULT_SONNET_MODEL",
                    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
                    "CLAUDE_CODE_SUBAGENT_MODEL",
                ):
                    env[key] = model
    if api_key:
        env["ANTHROPIC_AUTH_TOKEN"] = api_key
    if chat.context_window and chat.context_window > 0:
        env["Y_CONTEXT_WINDOW"] = str(chat.context_window)
    if chat_id:
        env["Y_CHAT_ID"] = chat_id
    if trace_id:
        env["Y_TRACE_ID"] = trace_id
    if role:
        env["Y_ROLE"] = role
        env["Y_TOPIC"] = role  # transition mirror for old sessions/tools
    if last_message_id:
        env["Y_MESSAGE_ID"] = last_message_id
    if from_chat:
        env["Y_FROM_CHAT"] = from_chat
    env, unset_env = _apply_auth_mode(env, getattr(node, "auth_mode", None))

    return {
        "prompt": user_prompt,
        "images": user_images,
        "input_ids": [] if continuation_prompt is not None else [m.id for m in selected_inputs if m.id],
        "cmd": cmd,
        "env": env,
        "unset_env": unset_env,
        "cwd": cwd,
        "node": node,
        "session_id": session_id,
        "resume": resume,
        "last_message_id": last_message_id,
        "model": model,
        "messages": messages,
    }



class CodexProviderConfigError(ValueError):
    """A codex bot has no relay base_url or api_key. There is no host-config fallback."""


def build_codex_resume_cmd(thread_id: str, model: str = None, exam_isolation: bool = False) -> list:
    """`codex exec resume` for a known thread. The thread id is argv[3]."""
    cmd = ["codex", "exec", "resume", thread_id, "--json"]
    if not exam_isolation:
        cmd.extend(["--dangerously-bypass-approvals-and-sandbox", "--ignore-user-config"])
    cmd.append("--skip-git-repo-check")
    if model:
        cmd.extend(["-m", model])
    return cmd


def codex_harness() -> str:
    """`exec` unless the deployment opts into `Y_CODEX_HARNESS=app-server`."""
    value = (os.environ.get("Y_CODEX_HARNESS") or "").strip().lower()
    return CODEX_APP_SERVER_HARNESS if value == CODEX_APP_SERVER_HARNESS else "exec"


def build_codex_app_server_cmd(model: str = None) -> list:
    """`codex app-server` behind the stdin pipe for one turn.

    Fresh vs resume is not argv: the agent module writes `thread/start` or
    `thread/resume` from the launch's resume id. The approval/sandbox policy
    comes from the per-launch staged CODEX_HOME config.
    """
    cmd = ["codex", "app-server", "--listen", "stdio://"]
    if model:
        cmd.extend(["-c", f'model="{model}"'])
    return cmd


def build_codex_provider_args(bot_config, entry: dict = None) -> list:
    """Five `-c` pairs that point Codex at this entry's relay. The key stays off argv."""
    base_url = provider_base_url(
        (entry or {}).get("base_url") or getattr(bot_config, "base_url", None),
        "codex",
        getattr(bot_config, "api_key", None),
    )
    api_key = ((entry or {}).get("api_key") or getattr(bot_config, "api_key", None) or "").strip()
    missing = []
    if not base_url:
        missing.append("base_url")
    if not api_key:
        missing.append("api_key")
    if missing:
        name = getattr(bot_config, "name", None) or "?"
        raise CodexProviderConfigError(
            f"codex bot {name!r} requires {' and '.join(missing)} (no host config fallback)"
        )
    return [
        "-c", 'model_provider="y-codex"',
        "-c", 'model_providers.y-codex.name="y-codex"',
        "-c", f'model_providers.y-codex.base_url="{base_url}"',
        "-c", 'model_providers.y-codex.wire_api="responses"',
        "-c", 'model_providers.y-codex.env_key="OPENAI_API_KEY"',
    ]


def _workspace_env() -> dict:
    """Forward the deployment workspace. Empty or unset forwards nothing."""
    value = os.environ.get("Y_AGENT_WORKSPACE")
    if value is None or not value.strip():
        return {}
    return {"Y_AGENT_WORKSPACE": value}


# The owner's language is resolved at the launch boundary (todo 4664) so every
# backend inherits it and the session's CLI can read the chat-owner snapshot
# instead of the node login's own preference.
LANGUAGE_DIRECTIVES = {
    "en": (
        "[y-agent] Owner language preference: en (English). Write new todo name / "
        "desc / --progress, chat replies, awaiting --note, notes and dispatch "
        "callbacks in English. Never translate existing text, another user's text "
        "or shared text; commit messages and repository docs stay English."
    ),
    "zhs": (
        "[y-agent] 主人语言偏好：zhs（简体中文）。新写的 todo name / desc / --progress、"
        "聊天回复、awaiting 的 --note、笔记和 dispatch 回调都用简体中文。"
        "不得翻译已有文本、他人的文本或共享文本；commit message 和仓库文档保持英文。"
    ),
}


def language_directive(language: str) -> str:
    """One-line launch directive naming the owner's effective language."""
    resolved = normalize_language(language)
    return LANGUAGE_DIRECTIVES.get(resolved, LANGUAGE_DIRECTIVES[DEFAULT_LANGUAGE])


def session_language(user_id: int, trace_id: str = None) -> str:
    """Effective language for this launch, defaulting on any read fault.

    The chat's trace todo may carry its own language (todo 4687); otherwise the
    owner's account preference applies. Resolution lives in
    `storage.service.user_preference`, so launch, notices and CLI/UI agree.
    """
    try:
        return resolve_trace_language(user_id, trace_id)
    except Exception:
        logger.exception("session_language: language read failed for user {}", user_id)
        return DEFAULT_LANGUAGE


def apply_session_language(params: dict, language: str) -> None:
    """Prepend the language directive and export the snapshot for one launch.

    Applied on every launch, fresh or resume: compaction may drop an earlier turn.
    """
    resolved = normalize_language(language)
    params["prompt"] = f"{language_directive(resolved)}\n\n{params['prompt']}"
    params["env"] = {**params.get("env", {}), "Y_AGENT_LANGUAGE": resolved}


def apply_manager_identity(params: dict, chat) -> None:
    """Export the Manager identity/tag env for root Manager launches.

    Tag Manager identities are bare registered tags (todo 5051);
    `Y_MANAGER_IDENTITY` carries the same value as `Y_MANAGER_TAG` for
    compatibility, while the general Manager exports only the identity.
    """
    identity = getattr(chat, "manager_identity", None)
    if getattr(chat, "role", None) == "manager":
        identity = identity or "general"
    if not identity:
        return
    env = {**params.get("env", {}), "Y_MANAGER_IDENTITY": identity}
    if identity != "general":
        env["Y_MANAGER_TAG"] = identity
    params["env"] = env


def build_codex_env(bot_config, chat_id: str = None, trace_id: str = None,
                    role: str = None, last_message_id: str = None,
                    api_key: str = None, from_chat: str = None) -> dict:
    """Codex subprocess env. OPENAI_API_KEY is the relay credential, never an argv flag."""
    env = {
        "OPENAI_API_KEY": api_key if api_key is not None else bot_config.api_key,
        "TZ": os.getenv("Y_AGENT_TIMEZONE") or "Asia/Shanghai",
        **_workspace_env(),
    }
    if chat_id:
        env["Y_CHAT_ID"] = chat_id
    if trace_id:
        env["Y_TRACE_ID"] = trace_id
    if role:
        env["Y_ROLE"] = role
        env["Y_TOPIC"] = role
    if last_message_id:
        env["Y_MESSAGE_ID"] = last_message_id
    if from_chat:
        env["Y_FROM_CHAT"] = from_chat
    return env


def _recheck_resume_gate(user_id: int, chat, measurement, current_limit, pending_limit):
    """Refuse a cold over-limit resume with a fresh clock, right before launch.

    Admission may have allowed a warm request that ages out while queued. The
    worker takes its own clock here, before any provider call; a fresh launch
    is never gated.
    """
    from storage.service.resume_gate import (
        decision_clock, limit_bounds, policy_refusal, resolve_measurement,
    )

    if current_limit is None and pending_limit is None and measurement is None:
        current_limit, pending_limit = limit_bounds(user_id, chat)
    if measurement is None and (current_limit is not None or pending_limit is not None):
        measurement = resolve_measurement(
            user_id, chat, limit_applicable=True, now=decision_clock(),
        )
    refusal = policy_refusal(
        user_id, chat, measurement, current_limit, pending_limit, now=decision_clock(),
    )
    if refusal:
        raise RuntimeError(f"chat_read_only:{refusal.reason}: {refusal}")


def _build_codex_params(chat, chat_id: str, user_id: int, bot_config, vm_name: str = None,
                        work_dir: str = None, trace_id: str = None, role: str = None,
                        continuation_from_id: str = None, handled_input_ids=None,
                        measurement=None, current_limit=None, pending_limit=None,
                        entry: dict = None, continuation_prompt: str = None) -> dict:
    """Extract prompt, build cmd/env/cwd for codex. Resume only when work_dir still matches."""
    messages = list(chat.messages)
    selected_inputs = select_run_inputs(messages, continuation_from_id, handled_input_ids)
    if continuation_prompt is not None:
        user_prompt, user_images = continuation_prompt, []
    else:
        user_prompt, user_images = _prompt_from_inputs(selected_inputs)
    reasoning_effort = resolve_reasoning_effort(selected_inputs, "codex")
    from_chat = dispatch_from_chat(messages)

    from agent.chat_target import layout
    node = layout(user_id, getattr(chat, "execution_target", None))
    last_message_id = messages[-1].id if messages else None
    cwd = work_dir or node.work_dir or os.path.expanduser(os.environ.get("VM_WORK_DIR_CLI") or os.getcwd())
    model = _entry_model(entry, bot_config)

    thread_id = codex_resume_thread(getattr(chat, "backend", None) or "codex", chat.external_id, chat.work_dir == cwd)
    resume = bool(thread_id)
    if resume:
        _recheck_resume_gate(user_id, chat, measurement, current_limit, pending_limit)
    provider_args = build_codex_provider_args(bot_config, entry)
    env = validate_launch_env(getattr(chat, "launch_env", None), strict=False)
    # Exam runs use the sandbox policy in their per-run CODEX_HOME config.
    exam_isolation = env.get("CODEX_ISOLATION") == "exam"
    harness = codex_harness()

    # The catalog launch uses this window for both report and compaction. A
    # missing row or a failed read leaves the launch on the bundled catalog.
    context_window = None
    if model and not exam_isolation:
        try:
            from storage.service import model_context

            context_window = model_context.get_context_window(model)
        except Exception as exc:
            logger.warning(
                "codex context window query failed: chat_id={} error={}",
                chat_id, type(exc).__name__,
            )

    if harness == CODEX_APP_SERVER_HARNESS:
        cmd = build_codex_app_server_cmd(model)
        cmd.extend(provider_args)
    elif resume and thread_id:
        cmd = build_codex_resume_cmd(thread_id, model, exam_isolation=exam_isolation)
        cmd.extend(provider_args)
    else:
        cmd = ["codex", "exec", "--json"]
        if not exam_isolation:
            cmd.extend(["--dangerously-bypass-approvals-and-sandbox", "--ignore-user-config"])
        cmd.append("--skip-git-repo-check")
        thread_id = None
        cmd.extend(provider_args)
        if cwd:
            cmd.extend(["-C", cwd])
        if model:
            cmd.extend(["-m", model])

    if reasoning_effort:
        cmd.extend(["-c", f'model_reasoning_effort="{reasoning_effort}"'])

    user_prompt = with_codex_skill_preamble(
        user_prompt, chat_service.canonical_skill_name(chat.skill), resume,
    )

    env.update(build_codex_env(bot_config, chat_id, trace_id, role, last_message_id,
                               api_key=_entry_api_key(entry, bot_config),
                               from_chat=from_chat))
    return {
        "prompt": user_prompt,
        "images": user_images,
        "input_ids": [] if continuation_prompt is not None else [m.id for m in selected_inputs if m.id],
        "cmd": cmd,
        "env": env,
        "unset_env": [],
        "cwd": cwd,
        "node": node,
        "thread_id": thread_id,
        "session_id": thread_id,
        "resume": resume,
        "last_message_id": last_message_id,
        "model": model,
        "context_window": context_window,
        "harness": harness,
        "exam_isolation": exam_isolation,
        "messages": messages,
    }


def pi_resume_session(stored_backend, external_id, work_dir_matches):
    """Never pass a foreign backend's handle to pi."""
    if stored_backend and stored_backend != "pi":
        raise agent_config.BackendMismatchError(chat_backend=stored_backend, other_backend="pi")
    return external_id if external_id and work_dir_matches else None


def build_pi_cmd(provider, session_id=None, reasoning_effort=None):
    name, definition = provider
    # RPC mode keeps one long-lived process that accepts `steer` commands on
    # stdin; print mode (`-p --mode json`) has no mid-turn input channel.
    cmd = ["pi", "--mode", "rpc", "--approve",
           "--model", f"{name}/{definition['models'][0]['id']}"]
    if session_id:
        cmd.extend(["--session", session_id])
    if reasoning_effort:
        cmd.extend(["--thinking", reasoning_effort])
    view = _agents_view_root()
    cmd.extend([
        "--tools", "read,bash,edit,write,grep,find",
        "--append-system-prompt", os.path.join(view, "AGENTS.md"),
        "--skill", os.path.join(view, "skills"),
    ])
    return cmd


def build_pi_env(bot_config, chat_id=None, trace_id=None, role=None, last_message_id=None,
                 from_chat=None, api_key=None):
    env = build_codex_env(bot_config, chat_id, trace_id, role, last_message_id,
                          api_key=api_key, from_chat=from_chat)
    env["Y_PI_API_KEY"] = env.pop("OPENAI_API_KEY")
    return env


def _build_pi_params(chat, chat_id, user_id, bot_config, vm_name=None,
                     work_dir=None, trace_id=None, role=None,
                     continuation_from_id=None, handled_input_ids=None,
                     measurement=None, current_limit=None, pending_limit=None, entry=None):
    from agent.chat_target import layout
    from agent.pi_models import build_pi_provider

    messages = list(chat.messages)
    selected = select_run_inputs(messages, continuation_from_id, handled_input_ids)
    prompt, images = _prompt_from_inputs(selected)
    reasoning_effort = resolve_reasoning_effort(selected, "pi")
    from_chat = dispatch_from_chat(messages)
    node = layout(user_id, getattr(chat, "execution_target", None))
    cwd = work_dir or node.work_dir or os.path.expanduser(os.environ.get("VM_WORK_DIR_CLI") or os.getcwd())
    session_id = pi_resume_session(chat.backend, chat.external_id, chat.work_dir == cwd)
    if session_id:
        _recheck_resume_gate(user_id, chat, measurement, current_limit, pending_limit)
    model = _entry_model(entry, bot_config)
    context_window = None
    if model:
        try:
            from storage.service import model_context
            context_window = model_context.get_context_window(model, user_id=user_id)
        except Exception as exc:
            logger.warning("pi context window query failed: chat_id={} error={}", chat_id, type(exc).__name__)
    provider = build_pi_provider(bot_config, entry, model, context_window)
    cmd = build_pi_cmd(provider, session_id, reasoning_effort)
    last_message_id = messages[-1].id if messages else None
    env = validate_launch_env(getattr(chat, "launch_env", None), strict=False)
    env.update(build_pi_env(bot_config, chat_id, trace_id, role, last_message_id,
                            from_chat=from_chat,
                            api_key=_entry_api_key(entry, bot_config)))
    return {
        "prompt": with_codex_skill_preamble(
            prompt, chat_service.canonical_skill_name(chat.skill), bool(session_id),
        ),
        "images": images, "input_ids": [m.id for m in selected if m.id],
        "cmd": cmd, "env": env, "unset_env": [], "cwd": cwd, "node": node,
        "session_id": session_id, "resume": bool(session_id),
        "last_message_id": last_message_id, "model": model,
        "provider": provider, "messages": messages,
    }


def agy_resume_conversation(stored_backend, external_id, work_dir_matches):
    """Never pass a foreign backend's handle to agy."""
    if stored_backend and stored_backend != "agy":
        raise agent_config.BackendMismatchError(chat_backend=stored_backend, other_backend="agy")
    return external_id if external_id and work_dir_matches else None


def build_agy_env(chat_id=None, trace_id=None, role=None, last_message_id=None,
                  from_chat=None):
    """agy credentials are the node's own login; the launch carries no API key."""
    env = {
        "TZ": os.getenv("Y_AGENT_TIMEZONE") or "Asia/Shanghai",
        **_workspace_env(),
    }
    if chat_id:
        env["Y_CHAT_ID"] = chat_id
    if trace_id:
        env["Y_TRACE_ID"] = trace_id
    if role:
        env["Y_ROLE"] = role
        env["Y_TOPIC"] = role
    if last_message_id:
        env["Y_MESSAGE_ID"] = last_message_id
    if from_chat:
        env["Y_FROM_CHAT"] = from_chat
    return env


def _build_agy_params(chat, chat_id, user_id, bot_config, vm_name=None,
                      work_dir=None, trace_id=None, role=None,
                      continuation_from_id=None, handled_input_ids=None,
                      entry=None):
    """Extract prompt, build cmd/env/cwd for agy. Resume only when work_dir still matches.

    No relay credential: the node's existing `agy` login is the whole auth
    story. The model is the plain id and the declared effort level travels as
    a separate `--effort` flag.
    """
    from agent.agy import AGY_AGENT_NAME, IMAGE_UNSUPPORTED, build_agy_argv
    from agent.chat_target import layout

    messages = list(chat.messages)
    selected = select_run_inputs(messages, continuation_from_id, handled_input_ids)
    prompt, images = _prompt_from_inputs(selected)
    if images:
        raise ValueError(IMAGE_UNSUPPORTED)
    reasoning_effort = resolve_reasoning_effort(selected, "agy")
    from_chat = dispatch_from_chat(messages)
    node = layout(user_id, getattr(chat, "execution_target", None))
    cwd = work_dir or node.work_dir or os.path.expanduser(os.environ.get("VM_WORK_DIR_CLI") or os.getcwd())
    session_id = agy_resume_conversation(chat.backend, chat.external_id, chat.work_dir == cwd)
    model = _entry_model(entry, bot_config)
    cmd = build_agy_argv(model, session_id, reasoning_effort, AGY_AGENT_NAME)
    last_message_id = messages[-1].id if messages else None
    env = validate_launch_env(getattr(chat, "launch_env", None), strict=False)
    env.update(build_agy_env(chat_id, trace_id, role, last_message_id,
                             from_chat=from_chat))
    return {
        "prompt": with_codex_skill_preamble(
            prompt, chat_service.canonical_skill_name(chat.skill), bool(session_id),
        ),
        "images": [], "input_ids": [m.id for m in selected if m.id],
        "cmd": cmd, "env": env, "unset_env": [], "cwd": cwd, "node": node,
        "session_id": session_id, "resume": bool(session_id),
        "last_message_id": last_message_id, "model": model, "messages": messages,
    }


def dsh_resume_session(stored_backend, external_id, work_dir_matches):
    """Never pass a foreign backend's handle to dsh.

    A dsh session header records its cwd, and dsh refuses a mismatch, so a
    handle from another work dir is not resumable either.
    """
    if stored_backend and stored_backend != "dsh":
        raise agent_config.BackendMismatchError(chat_backend=stored_backend, other_backend="dsh")
    return external_id if external_id and work_dir_matches else None


DSH_HOME_DEFAULT = "/Users/roy/luohy15/agent/dsh"

# The module that authors the dsh launch overrides (todo 4598). Its source and
# publish are the S5 sub-task in code/y-module; until it is published, disabled
# or unreadable, every launch renders the host-generated base patch.
DSH_OVERRIDES_MODULE = "agent"
# One launch per closeout relaunch; a 60s window keeps a turn's relaunches on
# one bundle and still applies a publish to the next turn.
DSH_OVERRIDES_TTL_SECONDS = 60.0

# owner -> (monotonic load time, bundle), plus the locks serializing loads.
_dsh_overrides_cache: dict = {}
_dsh_overrides_locks: dict = {}
_dsh_overrides_cache_guard = threading.Lock()


def _dsh_overrides_lock(owner) -> "threading.Lock":
    with _dsh_overrides_cache_guard:
        return _dsh_overrides_locks.setdefault(owner, threading.Lock())


def _clear_dsh_overrides_cache() -> None:
    """Drop every cached bundle (process restart, or a caller-forced reload)."""
    with _dsh_overrides_cache_guard:
        _dsh_overrides_cache.clear()
        _dsh_overrides_locks.clear()


def _dsh_overrides_manifest(user_id: int) -> object:
    """The owner's published overrides manifest, or None when unavailable.

    The transport is the module's immutable bundle in the shared bucket, not
    the API-hosted module JSON surface: the worker Lambda carries only the
    storage and agent layers, so the in-process module runtime does not exist
    and the sync JSON call cannot run on the dispatch event loop either
    (todo 4598 review B1). `agent.dsh_module_bundle` repeats the same
    per-version scope and admission gates while reading `overrides/*` from the
    verified `api.zip`, without executing module code.

    A missing module, a disabled one, a module with no active version, a
    missing bucket and a hash mismatch all return None so the caller launches
    on the host-generated base patch.
    """
    from agent import dsh_module_bundle

    try:
        return dsh_module_bundle.load_module_overrides(user_id, DSH_OVERRIDES_MODULE)
    except Exception as exc:
        logger.debug("dsh overrides: module read raised: {}", exc)
        return None


def _dsh_overrides_bundle(manifest, user_id: int):
    """Validate one transport manifest into the bundle this launch renders.

    The manifest carries the launch template and its plugin sources. When no
    manifest is available (module absent, disabled, unreachable or not
    published to this owner) the launch renders the host-generated base patch,
    with the host's OpenRouter normalization plugin and no other plugin; that
    one fallback is logged as `dsh_overrides_unavailable` (todo 4598
    no-defaults decision, superseding D8). An available but invalid bundle
    keeps `render`'s behavior: prose skipped, each individually valid plugin
    kept.
    """
    from agent import dsh_overrides

    if not isinstance(manifest, dict):
        bundle = dsh_overrides.empty_bundle()
    else:
        sources = manifest.get("sources")
        document = {key: value for key, value in manifest.items() if key != "sources"}
        bundle, build_codes = dsh_overrides.bundle_from_json(document, sources)
        if bundle is None:
            logger.warning("dsh_overrides_invalid owner={}: {}", user_id, build_codes)
            bundle = dsh_overrides.empty_bundle()
        else:
            bundle = dsh_overrides.DshOverrides(
                launch_yaml=bundle.launch_yaml,
                plugins=bundle.plugins,
                source="module",
                version=bundle.version,
                placeholder=bundle.placeholder,
            )
            codes = build_codes + dsh_overrides.schema_check(bundle)
            if codes:
                # `render` drops the invalid prose and keeps each valid plugin;
                # the launch never fails on a bad publish.
                logger.warning("dsh_overrides_invalid owner={}: {}", user_id, codes)
    bundle, used_fallback = dsh_overrides.ensure_openrouter_plugin(bundle)
    if used_fallback:
        logger.warning(
            "dsh_overrides_unavailable owner={}: using the host OpenRouter fallback",
            user_id,
        )
    return bundle


def load_dsh_overrides(user_id: int, now=None, getter=None):
    """The dsh overrides bundle this owner's next launch renders (todo 4598, S3).

    `getter(owner)` supplies the transport manifest and defaults to the
    owner-scoped host JSON call into the `agent` module. The result is cached
    per owner for `DSH_OVERRIDES_TTL_SECONDS`; `now` is an optional fixed
    timestamp (seconds on the same clock) for callers and checks that do not
    want to wait, and defaults to a monotonic timer so a wall-clock adjustment
    cannot pin a stale bundle. A lock per owner keeps two launches from
    loading the same bundle twice.

    Every unavailable path yields the bundle-less base patch: the module does
    not exist yet, is disabled, has no API half, returns a malformed manifest,
    or its bundle cannot be read. An available but invalid bundle is returned
    for `render` to drop the bad prose and keep the valid plugins. Nothing here
    raises.
    """
    import time as _time

    clock = now if now is not None else _time.monotonic()
    fetch = getter if getter is not None else _dsh_overrides_manifest
    with _dsh_overrides_lock(user_id):
        cached = _dsh_overrides_cache.get(user_id)
        if cached is not None and clock - cached[0] < DSH_OVERRIDES_TTL_SECONDS:
            return cached[1]
        try:
            manifest = fetch(user_id)
        except Exception as exc:
            logger.debug("dsh overrides: transport raised: {}", exc)
            manifest = None
        bundle = _dsh_overrides_bundle(manifest, user_id)
        if bundle.source == "module":
            logger.info(
                "dsh overrides: module bundle owner={} version={} plugins={}",
                user_id, bundle.version, len(bundle.plugins),
            )
        _dsh_overrides_cache[user_id] = (clock, bundle)
        return bundle


def build_dsh_env(bot_config, chat_id=None, trace_id=None, role=None, last_message_id=None,
                  base_url=None, dsh_home=None, api_key=None, from_chat=None,
                  agents_home=None):
    """dsh launch env: DeepSeek credentials plus a per-launch DSH_HOME.

    The model and effort travel in the launch patch, not this env. dsh reads
    `DEEPSEEK_BASE_URL` (Anthropic Messages root) and `DEEPSEEK_API_KEY`.
    The default `DSH_HOME` is absolute because the session tree has a fixed
    archive path on the node; the worker may be a Lambda process whose `$HOME`
    is not the execution node's home, so a leading `~/` would expand in the
    wrong place. `chat.launch_env` may still isolate it per launch.
    `DSH_AGENTS_HOME` is the absolute combined view root (composed
    `AGENTS.md` plus two-zone `skills/`) shared with the launch preamble
    (todo 4836).
    """
    resolved_base = base_url if base_url is not None else getattr(bot_config, "base_url", "")
    key = (api_key if api_key is not None else getattr(bot_config, "api_key", "")) or ""
    key = key.strip()
    missing = [name for name, value in (("base_url", resolved_base), ("api_key", key))
               if not (value or "").strip()]
    if missing:
        name = getattr(bot_config, "name", None) or "?"
        raise ValueError(
            f"dsh bot {name!r} requires {' and '.join(missing)} (no host config fallback)"
        )
    env = {
        "TZ": os.getenv("Y_AGENT_TIMEZONE") or "Asia/Shanghai",
        **_workspace_env(),
        "DSH_PERMISSION_MODE": "danger-full-access",
        "DSH_HOME": dsh_home or DSH_HOME_DEFAULT,
        "DSH_AGENTS_HOME": agents_home or _agents_view_root(),
        "DEEPSEEK_BASE_URL": provider_base_url(
            resolved_base, "dsh", key or None,
        ),
        "DEEPSEEK_API_KEY": key,
    }
    if chat_id:
        env["Y_CHAT_ID"] = chat_id
    if trace_id:
        env["Y_TRACE_ID"] = trace_id
    if role:
        env["Y_ROLE"] = role
        env["Y_TOPIC"] = role
    if last_message_id:
        env["Y_MESSAGE_ID"] = last_message_id
    if from_chat:
        env["Y_FROM_CHAT"] = from_chat
    return env


def _dsh_dev_context_window(user_id, trace_id, model):
    """The dev-trace context window for this launch, or None (todo 4677).

    Runs off the event loop because it queries the trace's chats and the model
    catalog. A non-dev trace, an unresolved model, or a query error yields
    None, which leaves the launch patch byte-identical: without
    `context_window` the prompt plugin registers no context snapshot.
    """
    from storage.service import chat as chat_service
    from storage.service import model_context

    try:
        if not chat_service.is_dev_trace(user_id, trace_id):
            return None
        return model_context.get_context_window(model)
    except Exception as exc:
        logger.warning("dsh dev context snapshot unavailable trace={}: {}", trace_id, exc)
        return None


def _build_dsh_params(chat, chat_id, user_id, bot_config, vm_name=None,
                      work_dir=None, trace_id=None, role=None,
                      continuation_from_id=None, handled_input_ids=None,
                      entry=None, overrides=None, dev_context_window=None,
                      continuation_prompt=None):
    """Extract prompt, build cmd/env/cwd for dsh. Resume only when work_dir matches.

    Model and reasoning effort live in the launch patch; the env carries the
    DeepSeek endpoint and key. A chat's `launch_env` may isolate `DSH_HOME`
    (the benchmark runner does this per run) or `DSH_AGENTS_HOME`.

    `overrides` is the bundle `_start_detached` resolved (it is loaded on a
    worker thread, never on the dispatch event loop); when omitted here the
    bundle is loaded inline, which is fine off-loop. `dev_context_window` is
    the caller-resolved dev-trace window: when present this turn starts a
    context snapshot anchored at the launch input's timestamp (todo 4677).
    """
    from agent.dsh import build_dsh_argv, patch_path
    from agent.chat_target import layout

    messages = list(chat.messages)
    selected = select_run_inputs(messages, continuation_from_id, handled_input_ids)
    if continuation_prompt is not None:
        prompt, images = continuation_prompt, []
    else:
        prompt, images = _prompt_from_inputs(selected)
    reasoning_effort = resolve_reasoning_effort(selected, "dsh")
    from_chat = dispatch_from_chat(messages)
    node = layout(user_id, getattr(chat, "execution_target", None))
    cwd = work_dir or node.work_dir or os.path.expanduser(os.environ.get("VM_WORK_DIR_CLI") or os.getcwd())
    session_id = dsh_resume_session(chat.backend, chat.external_id, chat.work_dir == cwd)
    model = _entry_model(entry, bot_config)
    backend_version = getattr(chat, "backend_version", None)
    backend_binary = None
    if backend_version:
        from agent.dsh import dsh_version_binary
        backend_binary = dsh_version_binary(backend_version)
    cmd = build_dsh_argv(patch_path=patch_path(chat_id), session_id=session_id,
                         binary=backend_binary)
    last_message_id = messages[-1].id if messages else None
    env = validate_launch_env(getattr(chat, "launch_env", None), strict=False)
    dsh_api_key = _entry_api_key(entry, bot_config)
    env.update(build_dsh_env(
        bot_config, chat_id, trace_id, role, last_message_id,
        base_url=(entry or {}).get("base_url"), dsh_home=env.get("DSH_HOME"),
        api_key=dsh_api_key, from_chat=from_chat,
        agents_home=env.get("DSH_AGENTS_HOME"),
    ))
    # OpenRouter rejects the adapter's enabled thinking block (no budget_tokens),
    # so the launch patch disables thinking only on that pipe. Official
    # DeepSeek keeps the requested effort unchanged. The OpenCode route uses
    # the official native rows and disables the DeepSeek extension plugins.
    patch_pipe = provider_pipe_of(env.get("DEEPSEEK_BASE_URL"), dsh_api_key)
    patch_openrouter = patch_pipe == "openrouter"
    # Only the OpenRouter route needs a host model catalog: dsh follows the
    # provider's `/models` listing on api.deepseek.com alone, so the official
    # route keeps its built-in catalog and discovers modalities there (todo
    # 4590). An unknown or text-only model refuses this turn's images at the
    # adapter instead of letting dsh run and fail inside `read_image`.
    patch_image_input = False
    if patch_openrouter:
        from storage.service import model_context

        patch_image_input = model_context.get_image_capable(model)
    if images:
        provider_label = (entry or {}).get("provider") or patch_pipe or "row connection"
        if patch_pipe not in IMAGE_INPUT_PIPES:
            raise ValueError(
                f"model {model} on provider {provider_label} has no image input; "
                f"dsh image input requires an OpenRouter pipe with an image-capable model"
            )
        if not patch_image_input:
            raise ValueError(
                f"model {model} on provider {provider_label} has no image input; "
                f"dsh cannot read the attached image"
            )
    # Provider routing and the service tier are OpenRouter preset data carried
    # by the model string, not bot rows (todo 4762), so the launch's request
    # model is the bot's model unchanged.
    patch_model = model
    # The overrides bundle is resolved once per launch (cached per owner), so
    # the next turn after a publish renders the module's bytes without a
    # worker redeploy (plan D6); an unavailable module yields the host-generated
    # base patch (todo 4598 no-defaults decision). `_start_detached` loads it on
    # a worker thread; this inline load only runs when a caller drove the params
    # off the event loop.
    if overrides is None:
        overrides = load_dsh_overrides(user_id)
    # The dev-trace snapshot's elapsed-time anchor is the input that launched
    # this turn (todo 4677); the plugin falls back to its load time when the
    # patch carries no `started_at`.
    patch_started_at = None
    if dev_context_window and selected:
        patch_started_at = getattr(selected[-1], "unix_timestamp", None)
    return {
        "prompt": with_codex_skill_preamble(
            prompt, chat_service.canonical_skill_name(chat.skill), bool(session_id),
        ),
        "images": images,
        "input_ids": [] if continuation_prompt is not None else [m.id for m in selected if m.id],
        "cmd": cmd, "env": env, "unset_env": [], "cwd": cwd, "node": node,
        "session_id": session_id, "resume": bool(session_id),
        "last_message_id": last_message_id, "model": model,
        "patch_model": patch_model, "patch_effort": reasoning_effort,
        "patch_openrouter": patch_openrouter,
        "patch_pipe": patch_pipe,
        "patch_image_input": patch_image_input,
        "patch_overrides": overrides,
        "patch_context_window": dev_context_window,
        "patch_started_at": patch_started_at,
        "backend_version": backend_version,
        "messages": messages,
    }


def _persist_routing(chat_id, user_id, backend, bot_name, tier, provider_route=None,
                     image_provider_route=None):
    """Write the accepted bot only after the last refusal check has passed.

    `provider_route`, when supplied, pins a chat that had no pin yet (the
    quota-gated paid-route fallback, todo 4893). An existing pin is kept.
    `image_provider_route` is the image-input fallback's automatic pin (todo
    5194): it overrides any unusable existing pin, including an explicit
    creation-time `--provider` pin, whose explicit provenance is cleared so the
    chat stays on the image-capable route for later text turns.
    """
    from storage.repository import chat as chat_repo

    def patch(current):
        current.backend = backend
        current.bot_name = bot_name
        current.tier = tier
        if provider_route and not current.provider_route:
            current.provider_route = provider_route
        if image_provider_route:
            if current.provider_route_explicit and current.provider_route != image_provider_route:
                current.provider_route_explicit = False
            current.provider_route = image_provider_route
    return chat_repo.mutate_chat_locked(chat_id, patch, user_id=user_id)


async def _start_detached(chat, chat_id: str, user_id: int, bot_config,
                           vm_name: str = None, work_dir: str = None,
                           post_hooks: list = None, trace_id: str = None,
                           role: str = None, resume_5xx_retries: int = 0,
                           continuation_from_id: str = None,
                           handled_input_ids=None, measurement=None,
                           current_limit=None, pending_limit=None,
                           next_backend=None, next_bot=None, next_tier=None,
                           entry: dict = None,
                           codex_refusal_retries: int = 0,
                           continuation_prompt: str = None,
                           provider_failover_tried=None) -> None:
    """Start claude_code, codex, pi, agy or dsh as a detached tmux process on the chat node.

    Called from run_chat after chat loading, trace setup, and running flag are done.
    Starts tmux, registers in DynamoDB, returns immediately.
    Monitoring happens in the handler event loop.
    """
    from agent.ec2_wake import ensure_and_touch_vm
    from worker.process_manager import register_process

    # The caller supplies the launch backend. Do not re-derive it from the bot,
    # whose preferred backend may differ from the chat pin.
    effective_backend = next_backend
    # Image turns route only to an image-capable route on the same bot (todo
    # 5194). A continuation relaunch carries an internal continuation prompt
    # and counts as text-only; the turn's images were already delivered.
    turn_images = []
    if continuation_prompt is None:
        selected_inputs = select_run_inputs(
            list(chat.messages), continuation_from_id, handled_input_ids,
        )
        _prompt, turn_images = _prompt_from_inputs(selected_inputs)
    image_input = bool(turn_images)
    model_image_capable = None
    if image_input:
        from storage.service import model_context
        model_image_capable = model_context.get_image_capable
    # In-process provider routing (todo 4727): one chat, one upstream. The pin
    # is authoritative; otherwise the hash picks deterministically. Routes are
    # authoritative over the entry's base_url/model/key while the bot has them.
    # The subscription quota gate (todo 4893) excludes an unhealthy
    # subscription route so the bot's paid route takes over and is pinned once.
    # A health-check failure fails closed by excluding the bot's subscription
    # providers rather than drawing normally.
    try:
        excluded_providers = await asyncio.to_thread(
            excluded_providers_for_bot, user_id, bot_config,
        )
    except Exception as exc:
        logger.warning(
            "Subscription quota check failed for bot {} (chat {}): {}; failing closed to non-subscription routes",
            bot_config.name, chat_id, type(exc).__name__,
        )
        try:
            excluded_providers = subscription_providers_of(bot_config)
        except Exception:
            excluded_providers = set(SUBSCRIPTION_PROVIDERS)
    routing = resolve_chat_provider(
        bot_config, chat_id, getattr(chat, "provider_route", None), effective_backend,
        excluded_providers=excluded_providers,
        image_input=image_input,
        model_image_capable=model_image_capable,
    )
    if routing.source == "unsupported":
        raise ValueError(
            f"bot {bot_config.name!r} has provider routes but none serves backend "
            f"{effective_backend!r} (no host config fallback)"
        )
    if routing.source == "image_unsupported":
        bot_model = (entry or {}).get("model") or getattr(bot_config, "model", None)
        route_summary = ", ".join(
            f"{route.provider} ({route.model})" for route in routes_of(bot_config)
        ) or "none"
        raise ValueError(
            f"no image-capable provider route for model {bot_model!r} on bot "
            f"{bot_config.name!r} (routes: {route_summary}); image input requires an "
            f"OpenRouter route with an image-capable model"
        )
    quota_pin_provider = (
        routing.route.provider
        if routing.source == "quota" and routing.route is not None
        and not getattr(chat, "provider_route", None)
        else None
    )
    image_pin_provider = (
        routing.route.provider
        if routing.source == "image" and routing.route is not None
        else None
    )
    if routing.route is not None:
        entry = routed_entry(entry, routing.route)
        logger.info(
            "Provider route for chat {}: provider={} source={} model={}",
            chat_id, routing.route.provider, routing.source, routing.route.model,
        )
    elif routing.source == "quota_row":
        logger.warning(
            "Provider route fallback for chat {}: all subscription routes excluded for bot {}; "
            "using the bot row connection without a pin",
            chat_id, bot_config.name,
        )
    if effective_backend == "codex":
        params = _build_codex_params(chat, chat_id, user_id, bot_config,
                                     vm_name=vm_name, work_dir=work_dir,
                                     trace_id=trace_id, role=role,
                                     continuation_from_id=continuation_from_id,
                                     handled_input_ids=handled_input_ids,
                                     measurement=measurement,
                                     current_limit=current_limit, pending_limit=pending_limit,
                                     entry=entry,
                                     continuation_prompt=continuation_prompt)
    elif effective_backend == "pi":
        params = _build_pi_params(chat, chat_id, user_id, bot_config,
                                  vm_name=vm_name, work_dir=work_dir, trace_id=trace_id, role=role,
                                  continuation_from_id=continuation_from_id,
                                  handled_input_ids=handled_input_ids,
                                  measurement=measurement,
                                  current_limit=current_limit, pending_limit=pending_limit,
                                  entry=entry)
    elif effective_backend == "agy":
        params = _build_agy_params(chat, chat_id, user_id, bot_config,
                                   vm_name=vm_name, work_dir=work_dir,
                                   trace_id=trace_id, role=role,
                                   continuation_from_id=continuation_from_id,
                                   handled_input_ids=handled_input_ids,
                                   entry=entry)
    elif effective_backend == "dsh":
        # The bundle read is DB + S3 and must not block the dispatch loop, so
        # it runs on a worker thread (same shape as the MCP launch grant).
        launch_overrides = await asyncio.to_thread(load_dsh_overrides, user_id)
        # The dev-trace context snapshot is gated here (todo 4677): the trace
        # query and the model-catalog read also run off the loop, and None
        # (non-dev trace, no window, query error) keeps the patch unchanged.
        dev_context_window = None
        if trace_id:
            dev_context_window = await asyncio.to_thread(
                _dsh_dev_context_window, user_id, trace_id,
                _entry_model(entry, bot_config),
            )
        params = _build_dsh_params(chat, chat_id, user_id, bot_config,
                                   vm_name=vm_name, work_dir=work_dir,
                                   trace_id=trace_id, role=role,
                                   continuation_from_id=continuation_from_id,
                                   handled_input_ids=handled_input_ids,
                                   entry=entry, overrides=launch_overrides,
                                   dev_context_window=dev_context_window,
                                   continuation_prompt=continuation_prompt)
    elif effective_backend == "claude_code":
        params = _build_claude_code_params(chat, chat_id, user_id, bot_config,
                                            vm_name=vm_name, work_dir=work_dir,
                                            trace_id=trace_id, role=role,
                                            continuation_from_id=continuation_from_id,
                                            handled_input_ids=handled_input_ids,
                                            measurement=measurement,
                                            current_limit=current_limit, pending_limit=pending_limit,
                                            limits_from_launch=True,
                                            entry=entry,
                                            continuation_prompt=continuation_prompt)
    else:
        raise ValueError(f"Unsupported detached backend: {effective_backend!r}")
    chat, _ = _persist_routing(
        chat_id, user_id,
        next_backend or chat.backend,
        next_bot or chat.bot_name,
        next_tier or chat.tier,
        provider_route=quota_pin_provider,
        image_provider_route=image_pin_provider,
    )
    quota_pin_persisted = bool(
        quota_pin_provider and chat and chat.provider_route == quota_pin_provider
    )
    image_pin_persisted = bool(
        image_pin_provider and chat and chat.provider_route == image_pin_provider
    )

    require_launch_input(params, chat_id)

    # Every launch carries the chat's effective language so new text from this turn
    # follows the task's own language, else the owner's preference, even when the
    # node login belongs to someone else.
    apply_session_language(params, session_language(user_id, trace_id))
    apply_manager_identity(params, chat)

    # Set work_dir early
    cwd = params["cwd"]
    if not chat.work_dir:
        from storage.repository import chat as chat_repo
        chat_repo.mutate_chat_locked(
            chat_id, lambda current: setattr(current, "work_dir", current.work_dir or cwd),
            user_id=user_id,
        )

    # Wake the anchor node if needed. It stays the tunnel host when the chat
    # itself runs on a jump node.
    node = params["node"]
    ensure_and_touch_vm(node.anchor)
    from agent.chat_target import apply_launch, prepare_jump_launch
    if node.transport == "jump":
        prepare_jump_launch(node)
    params["cmd"], params["env"] = apply_launch(node, params["cmd"], params["env"])

    # The launch prompt is one input group. Claude completes it from
    # command_lifecycle; Codex completes it from turn.completed. Either way the
    # monitor rebuilds the ledger from this record.
    from agent.input_ledger import COMPLETED, SUBMITTED, native_input_uuid

    input_ids = params["input_ids"]
    launch_uuid = native_input_uuid(chat_id, f"launch:{chat.run_seq}:{input_ids[-1] if input_ids else 'none'}")
    mcp_material = None
    if effective_backend == "codex":
        from agent.codex import start_detached_codex_ssh
        session_id = await start_detached_codex_ssh(
            cmd=params["cmd"],
            prompt=params["prompt"],
            cwd=cwd,
            chat_id=chat_id,
            node=node,
            env=params["env"],
            images=params.get("images"),
            unset_env=params.get("unset_env"),
            model=params.get("model"),
            context_window=params.get("context_window"),
            harness=params.get("harness"),
            resume_thread_id=params.get("thread_id") if params.get("resume") else None,
            input_uuid=launch_uuid,
            exam_isolation=bool(params.get("exam_isolation")),
            agents_view=_agents_view_root(),
            kernel_version_root=_agents_root(),
        )
    elif effective_backend == "pi":
        from agent.pi_cli import start_detached_pi_ssh
        session_id = await start_detached_pi_ssh(
            cmd=params["cmd"], prompt=params["prompt"], cwd=cwd, chat_id=chat_id,
            node=node, env=params["env"], images=params.get("images"),
            unset_env=params.get("unset_env"), provider=params["provider"],
            input_uuid=launch_uuid, kernel_version_root=_agents_root(),
        )
    elif effective_backend == "agy":
        from agent.agy import start_detached_agy_ssh
        session_id = await start_detached_agy_ssh(
            cmd=params["cmd"], prompt=params["prompt"], cwd=cwd, chat_id=chat_id,
            node=node, env=params["env"], images=params.get("images"),
            unset_env=params.get("unset_env"),
        )
    elif effective_backend == "dsh":
        from agent.dsh import start_detached_dsh_ssh
        session_id = await start_detached_dsh_ssh(
            cmd=params["cmd"], prompt=params["prompt"], cwd=cwd, chat_id=chat_id,
            node=node, env=params["env"], images=params.get("images"),
            unset_env=params.get("unset_env"),
            model=params.get("patch_model"), effort=params.get("patch_effort"),
            pipe=params.get("patch_pipe"),
            bundle=params.get("patch_overrides"),
            image_input=bool(params.get("patch_image_input")),
            context_window=params.get("patch_context_window"),
            started_at=params.get("patch_started_at"),
            kernel_version_root=_agents_root(),
            backend_version=params.get("backend_version"),
        )
        if params.get("backend_version"):
            from storage.repository import chat as chat_repo
            launched_version = params["backend_version"]
            chat_repo.mutate_chat_locked(
                chat_id,
                lambda current: setattr(current, "backend_version_launched", launched_version),
                user_id=user_id,
            )
    else:
        from agent.claude_code import start_detached_ssh
        from agent.mcp import launch as mcp_launch
        mcp_material = await asyncio.to_thread(mcp_launch.prepare, user_id, chat_id, chat.run_seq)
        try:
            session_id = await start_detached_ssh(
                cmd=params["cmd"],
                prompt=params["prompt"],
                cwd=cwd,
                chat_id=chat_id,
                node=node,
                env=params["env"],
                images=params.get("images"),
                input_uuid=launch_uuid,
                mcp_material=mcp_material,
                unset_env=params.get("unset_env"),
                kernel_version_root=_agents_root(),
            )
        except Exception:
            mcp_launch.end(mcp_material)
            raise
    if mcp_material is not None and mcp_material.warning:
        from storage.util import generate_message_id, get_utc_iso8601_timestamp, get_unix_timestamp
        from storage.repository import chat as chat_repo
        def warn_mcp(current):
            if current.running and current.run_seq == chat.run_seq:
                current.messages.append(Message(
                    id=generate_message_id(), role="assistant", content=mcp_material.warning,
                    timestamp=get_utc_iso8601_timestamp(), unix_timestamp=get_unix_timestamp(),
                ))
        chat_repo.mutate_chat_locked(chat_id, warn_mcp, user_id=user_id)

    logger.info("_start_detached: tmux started chat_id={} session_id={}", chat_id, session_id)

    # Register in DynamoDB for monitoring
    try:
        register_process(
            chat_id=chat_id, user_id=user_id, vm_name=node.anchor.name,
            bot_name=bot_config.name, trace_id=trace_id, role=role,
            post_hooks=post_hooks, work_dir=cwd, session_id=session_id,
            backend_type=effective_backend,
            model=params.get("model"),
            initial_msg_count=len(chat.messages),
            resume_5xx_retries=resume_5xx_retries,
            input_groups={launch_uuid: input_ids},
            delivery_states={**{mid: COMPLETED for mid in (handled_input_ids or ())},
                             **{message_id: SUBMITTED for message_id in input_ids}},
            scope_first_id=input_ids[0] if input_ids else continuation_from_id,
            initial_message_ids=[m.id for m in chat.messages if m.id],
            run_seq=chat.run_seq,
            mcp_launch_id=mcp_material.launch_id if mcp_material is not None else None,
            target_id=node.name,
            codex_refusal_retries=codex_refusal_retries,
            resume_thread_id=params.get("thread_id") if params.get("resume") else None,
            codex_harness=params.get("harness") if effective_backend == "codex" else None,
            provider_route=routing.route.provider if routing.route is not None else None,
            provider_route_pinned=bool(
                routing.route is not None
                and (routing.pinned or quota_pin_persisted or image_pin_persisted)
            ),
            provider_failover_tried=_provider_tried_with(
                provider_failover_tried,
                routing.route.provider if routing.route is not None else None,
            ),
        )
    except Exception as e:
        if mcp_material is not None:
            from agent.mcp import launch as mcp_launch
            mcp_launch.end(mcp_material)
        logger.exception("register_process failed for chat {} (session_id={}): {}", chat_id, session_id, e)
        from storage.util import generate_message_id, get_utc_iso8601_timestamp, get_unix_timestamp
        from storage.repository import chat as chat_repo
        failure_message = f"Process registration failed: {type(e).__name__}: {str(e)}. The backend session may have started but cannot be monitored."
        def fail_registration(current):
            if current.running and current.run_seq == chat.run_seq:
                current.running = False
                current.messages.append(Message(
                    id=generate_message_id(), role="assistant",
                    content=failure_message,
                    timestamp=get_utc_iso8601_timestamp(), unix_timestamp=get_unix_timestamp(),
                ))
        chat_repo.mutate_chat_locked(chat_id, fail_registration, user_id=user_id)
        raise
