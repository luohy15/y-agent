import os
import sys
import time
import click
import httpx
from pathlib import Path
from typing import Optional

from agent import agents_publish
from yagent.api_client import api_request, _http_error_detail
from storage.role import legacy_topic_to_role, validate_role
from storage.dto.chat import validate_launch_env
from yagent.chat.stream_client import stream_chat
from yagent.display_manager import DisplayManager
from yagent.input_manager import InputManager
from yagent.time_util import resolve_due_at, utc_to_local
from yagent.util.images import stage_image_path
from yagent.commands.module._local import import_local_cli
from yagent.commands.module._paths import source_dir
from .import_chat import import_chats
from .import_claude import import_claude
from .import_codex import import_codex
from .stop import stop_chat
from .attach import attach_images
from .attention import chat_attention
from .wakeup import chat_wakeup_group


class ChatHybridGroup(click.Group):
    """Built-in chat runtime commands with module-owned browse commands."""

    def _module_group(self) -> Optional[click.Group]:
        if not (source_dir("chat") / "cli.py").is_file():
            return None
        try:
            module = import_local_cli("chat")
            group = getattr(module, "group", None)
            if not isinstance(group, click.Group):
                raise TypeError("chat cli.py must export `group` (a click.Group)")
            return group
        except click.ClickException:
            raise
        except BaseException as exc:
            raise click.ClickException(f"Failed to load CLI for module 'chat': {exc}") from exc

    def list_commands(self, ctx: click.Context) -> list[str]:
        names = set(super().list_commands(ctx))
        module_group = self._module_group()
        if module_group is not None:
            names.update(module_group.list_commands(ctx))
        return sorted(names)

    def get_command(self, ctx: click.Context, cmd_name: str) -> Optional[click.Command]:
        builtin = super().get_command(ctx, cmd_name)
        if builtin is not None:
            return builtin
        module_group = self._module_group()
        if module_group is None:
            return None
        return module_group.get_command(ctx, cmd_name)


def _stop_chat(chat_id: str):
    try:
        api_request("POST", "/api/chat/stop", json={"chat_id": chat_id})
    except Exception:
        pass


def _stream_and_handle(chat_id: str, display_manager: DisplayManager, last_index: int = 0):
    """Stream messages. Returns (last_index, interrupted)."""
    try:
        last_index, status, data = stream_chat(chat_id, display_manager, last_index)
    except KeyboardInterrupt:
        _stop_chat(chat_id)
        return last_index, True

    if status == "interrupted":
        _stop_chat(chat_id)
        return last_index, True

    if status == "done":
        return last_index, False

    return last_index, True


def _message_text(msg: dict) -> str:
    """Extract plain text from a message dict (content may be str or parts list)."""
    content = msg.get("content")
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if part.get("type") == "text")
    return content or ""


def _references_block(msg: dict) -> str:
    """Render a References list when the assistant message carries links (search-backend citations)."""
    links = msg.get("links")
    if not links:
        return ""
    block = "\n\n**References:**\n"
    for i, link in enumerate(links, 1):
        if isinstance(link, dict):
            url = link.get("url", link.get("link", ""))
            title = link.get("title", url or f"Reference {i}")
            block += f"{i}. [{title}]({url})\n"
        else:
            block += f"{i}. [{link}]({link})\n"
    return block


_WAIT_TOOL_CONTENT_LIMIT = 4096


def _resolve_truncated_tool_content(chat_id: str, msg: dict) -> dict:
    """Replace truncated tool content with the full body from the content route.

    HTTP and transport failures keep the truncated preview so an interrupted
    ``--wait`` still prints something and exits 1 (todo 3515 review).
    """
    if not msg.get("content_truncated"):
        return msg
    tool_call_id = msg.get("tool_call_id")
    if not tool_call_id:
        return msg
    try:
        resp = api_request(
            "GET",
            "/api/chat/messages/content",
            params={"chat_id": chat_id, "tool_call_id": tool_call_id},
        )
        body = resp.json()
        content = body.get("content", "")
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        click.echo("failed to load full tool output; showing truncated text", err=True)
        return msg
    resolved = dict(msg)
    resolved["content"] = content
    resolved["content_truncated"] = False
    if isinstance(body, dict) and "content_length" in body:
        resolved["content_length"] = body["content_length"]
    return resolved


def _wait_for_reply(chat_id: str, timeout: int):
    """Poll the chat snapshot until the assistant reply is ready, then print it.

    Completion predicate (backend-agnostic, mirrors the SSE done event): chat
    `running == False` and the last message is an assistant message with no
    `tool_calls`. On timeout or interrupt, fall back to printing the chat_id and a
    stderr notice, then exit nonzero.
    """
    deadline = time.monotonic() + timeout
    while True:
        resp = api_request(
            "GET",
            "/api/chat/messages/snapshot",
            params={"chat_id": chat_id, "tool_content_limit": _WAIT_TOOL_CONTENT_LIMIT},
        )
        data = resp.json()
        messages = data.get("messages", [])

        if data.get("interrupted"):
            last = messages[-1]["data"] if messages else {}
            last = _resolve_truncated_tool_content(chat_id, last)
            text = _message_text(last)
            if text:
                click.echo(text)
            click.echo(f"chat interrupted (chat_id: {chat_id})", err=True)
            raise SystemExit(1)

        last = messages[-1]["data"] if messages else None
        if (
            last is not None
            and last.get("role") == "assistant"
            and not last.get("tool_calls")
            and not data.get("running")
        ):
            click.echo(_message_text(last) + _references_block(last))
            return

        if time.monotonic() >= deadline:
            click.echo(chat_id)
            click.echo(f"timed out waiting {timeout}s for reply (chat_id: {chat_id})", err=True)
            raise SystemExit(1)

        time.sleep(2)


def _skill_roots() -> list[Path]:
    """Skill directories the local preflight accepts (todo 4836).

    The combined view plus both source zones: kernel, user, and the generated
    view. Any existing root contributes its child skill directories; a
    personal skill is valid and an unknown name is rejected.
    """
    return [
        agents_publish.default_view_path() / 'skills',
        agents_publish.default_kernel_path() / 'skills',
        agents_publish.default_user_path() / 'skills',
    ]


def _installed_skill_names() -> list[str]:
    """List installed skill names across the view and both zones.

    Resolved fresh on every call (not frozen at import time) so a skill
    installed after process start is visible on the next invocation.
    """
    names = set()
    roots = _skill_roots()
    readable = []
    for skills_root in roots:
        if not skills_root.exists():
            continue
        if not skills_root.is_dir():
            raise OSError(f"not a directory: {skills_root}")
        readable.append(skills_root)
        for entry in skills_root.iterdir():
            if (entry / 'SKILL.md').is_file():
                names.add(entry.name)
    if not readable:
        raise OSError(f"none of {', '.join(str(root) for root in roots)} exist")
    return sorted(names)


def _validate_skill_name(skill: str) -> None:
    """Validate an explicit ``--skill`` value against locally installed skills.

    This is a caller-local preflight (exact match against the view and
    kernel/user zone skill directory names), not proof of remote/runtime
    capability: it does not verify project/plugin skills, role-inferred
    skills, or unsynchronized remote installations.
    """
    roots = _skill_roots()
    try:
        installed = _installed_skill_names()
    except OSError as exc:
        raise click.BadParameter(
            f"cannot read installed skills under {', '.join(str(root) for root in roots)}: {exc}",
            param_hint="'--skill'",
        ) from exc
    if skill in installed:
        return
    if skill in {"tag-manager", "module-manager"} and "manager" in installed:
        return
    raise click.BadParameter(
        f"unknown skill '{skill}'; not found under {', '.join(str(root) for root in roots)}. "
        f"Installed skills: {', '.join(installed)}",
        param_hint="'--skill'",
    )


def _caller_role(explicit, from_chat_id=None):
    value = explicit or os.environ.get("Y_ROLE") or legacy_topic_to_role(os.environ.get("Y_TOPIC"))
    if not value and not (from_chat_id or os.environ.get("Y_CHAT_ID")):
        value = "manager"
    try:
        return validate_role(value)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


def _fire_and_forget(
    message: str,
    images: tuple[str, ...],
    role: Optional[str],
    skill: Optional[str],
    chat_id: Optional[str],
    work_dir: Optional[str],
    trace_id: Optional[str],
    force_new: bool,
    fresh: bool,
    from_role: Optional[str],
    from_chat_id: Optional[str],
    bot: Optional[str],
    bot_tier: Optional[str],
    backend: Optional[str],
    reasoning_effort: Optional[str],
    backend_version: Optional[str] = None,
    provider_route: Optional[str] = None,
    tag: Optional[str] = None,
    identity: Optional[str] = None,
    wait: bool = False,
    wait_timeout: int = 300,
    execution_target: Optional[str] = None,
    launch_env: Optional[dict[str, str]] = None,
    callback: Optional[dict] = None,
):
    """POST a message to /api/chat/message and print the resulting chat_id.

    With ``wait`` set, block until the assistant reply is ready and print its
    content instead of just the chat_id.

    Precedence for ``trace_id`` / ``from_role`` / ``from_chat_id`` is:
    nonempty explicit flag > nonempty environment value (``Y_TRACE_ID`` /
    ``Y_ROLE`` / ``Y_CHAT_ID``) > terminal default (absent / ``'manager'`` /
    absent). ``from_chat_id`` is resolved before ``from_role`` so any chat
    context suppresses the terminal ``manager`` default. Resolved here, at
    invocation time, not as a static option default, so a value exported after
    process start is still honored.
    """
    if skill is not None:
        _validate_skill_name(skill)

    if not trace_id:
        trace_id = os.environ.get('Y_TRACE_ID') or None
    if not from_chat_id:
        from_chat_id = os.environ.get('Y_CHAT_ID')
    from_role = _caller_role(from_role, from_chat_id)

    payload = {
        "prompt": message,
        "force_new": force_new or fresh,
    }
    if launch_env is not None:
        payload["launch_env"] = launch_env
    if callback is not None:
        payload["callback"] = callback
    if from_role:
        payload.update(from_role=from_role, from_topic=from_role)
    if images:
        payload["images"] = [stage_image_path(image) for image in images]
    if role:
        payload["role"] = role
        payload["topic"] = role
    if tag:
        payload["tag"] = tag
    if identity:
        payload["identity"] = identity
    if skill:
        payload["skill"] = skill
    if chat_id:
        payload["chat_id"] = chat_id
    if trace_id:
        payload["trace_id"] = trace_id
    if work_dir:
        payload["work_dir"] = work_dir
    if execution_target:
        payload["execution_target"] = execution_target
    if from_chat_id:
        payload["from_chat_id"] = from_chat_id
    if bot:
        payload["bot_name"] = bot
    if bot_tier:
        payload["bot_tier"] = bot_tier
    if backend:
        payload["backend"] = backend
    if backend_version:
        payload["backend_version"] = backend_version
    if provider_route:
        payload["provider_route"] = provider_route
    if reasoning_effort:
        payload["reasoning_effort"] = reasoning_effort
    try:
        resp = api_request("POST", "/api/chat/message", json=payload)
        data = resp.json()
        if data.get("handoff_warning"):
            click.echo(data["handoff_warning"], err=True)
        if wait:
            _wait_for_reply(data["chat_id"], wait_timeout)
        else:
            click.echo(data["chat_id"])
    except httpx.HTTPStatusError as e:
        click.echo(f"Error: {_http_error_detail(e.response)}", err=True)
        raise SystemExit(1) from e


def _schedule_wakeup(
    message: str,
    chat_id: str,
    at: str,
    trace_id: Optional[str],
    from_role: Optional[str],
    from_chat_id: Optional[str],
):
    """POST a durable wakeup registration to /api/chat/wakeup (todo 3655).

    Same trace_id / from_role / from_chat_id precedence as `_fire_and_forget`:
    nonempty explicit flag > nonempty environment value > terminal default.
    """
    try:
        due_at = resolve_due_at(at)
    except ValueError as exc:
        click.echo(f"Error: {exc}", err=True)
        raise SystemExit(2) from exc

    if not trace_id:
        trace_id = os.environ.get('Y_TRACE_ID') or None
    if not from_chat_id:
        from_chat_id = os.environ.get('Y_CHAT_ID')
    from_role = _caller_role(from_role, from_chat_id)

    payload = {"chat_id": chat_id, "message": message, "due_at": due_at}
    if from_role:
        payload.update(from_role=from_role, from_topic=from_role)
    if trace_id:
        payload["trace_id"] = trace_id
    if from_chat_id:
        payload["from_chat_id"] = from_chat_id

    try:
        resp = api_request("POST", "/api/chat/wakeup", json=payload)
        data = resp.json()
        click.echo(f"{data['wakeup_id']} due {utc_to_local(due_at)}")
    except httpx.HTTPStatusError as e:
        click.echo(f"Error: {_http_error_detail(e.response)}", err=True)
        raise SystemExit(1) from e


def _interactive(
    chat_id: Optional[str],
    latest: bool,
    bot: Optional[str],
    bot_tier: Optional[str],
    prompt: Optional[str],
    reasoning_effort: Optional[str],
    work_dir: Optional[str] = None,
    execution_target: Optional[str] = None,
):
    """Interactive REPL (or one-off with -p)."""
    display_manager = DisplayManager()
    input_manager = InputManager(display_manager.console)
    work_dir = work_dir or os.getcwd()

    if latest:
        # Chat browsing is module-owned. If the module is unavailable, callers
        # can still resume explicitly with -c or use the host dispatch path.
        resp = api_request("GET", "/api/module/chat/list", params={"limit": 1})
        chats = resp.json()
        if not chats:
            click.echo("Error: No existing chats found")
            raise click.Abort()
        chat_id = chats[0]["chat_id"]

    last_index = 0
    if chat_id:
        last_index, interrupted = _stream_and_handle(chat_id, display_manager, last_index=0)
        if interrupted:
            return

    if prompt:
        payload = {"prompt": prompt, "bot_name": bot, "bot_tier": bot_tier, "work_dir": work_dir}
        if reasoning_effort:
            payload["reasoning_effort"] = reasoning_effort
        if execution_target:
            payload["execution_target"] = execution_target
        if chat_id:
            api_request("POST", "/api/chat/message", json={"chat_id": chat_id, **payload})
        else:
            resp = api_request("POST", "/api/chat", json=payload)
            chat_id = resp.json()["chat_id"]

        _stream_and_handle(chat_id, display_manager, last_index)
        return

    while True:
        try:
            user_input, is_multiline, num_lines = input_manager.get_input()
        except KeyboardInterrupt:
            break

        if input_manager.is_exit_command(user_input):
            break

        if not user_input:
            continue

        clear_lines = num_lines + 2 if is_multiline else 1
        sys.stdout.write("\033[A\033[2K" * clear_lines)
        sys.stdout.flush()

        payload = {"prompt": user_input, "bot_name": bot, "bot_tier": bot_tier, "work_dir": work_dir}
        if reasoning_effort:
            payload["reasoning_effort"] = reasoning_effort
        if execution_target:
            payload["execution_target"] = execution_target
        if chat_id:
            api_request("POST", "/api/chat/message", json={"chat_id": chat_id, **payload})
        else:
            resp = api_request("POST", "/api/chat", json=payload)
            chat_id = resp.json()["chat_id"]

        last_index, interrupted = _stream_and_handle(chat_id, display_manager, last_index)
        if interrupted:
            break


@click.group('chat', cls=ChatHybridGroup, invoke_without_command=True)
# Shared
@click.option('--chat-id', '-c', default=None, help='Target an existing chat')
# Fire-and-forget (default top-level mode)
@click.option('--message', '-m', default=None, help='Message to send (fire-and-forget)')
@click.option('--image', 'images', multiple=True, type=str, help='Image path or URL to attach. Repeat for multiple images.')
@click.option('--role', type=click.Choice(['manager', 'leader']), default=None, help='Target system role')
@click.option('--tag', default=None, help='Persistent Manager identity: @default or a registered tag (implies --role manager). Without --new, send a one-way internal message to that Manager\'s active session (any active Manager or leader may send; leader and tag Managers require an existing target); with --new, create a new root manager session (only gateway/user entry, the default Manager, or the same identity\'s --new self restart)')
@click.option('--identity', default=None, help='Alias of --tag')
@click.option('--topic', default=None, hidden=True)
@click.option('--skill', default=None, help='Skill to load on the target chat (defaults to role for non-manager roles)')
@click.option('--work-dir', default=None, help='Working directory for the chat')
@click.option('--env', 'env_values', multiple=True, metavar='KEY=VALUE', help='Launch environment for a new chat only. Repeat for multiple variables; reserved runtime/auth keys are rejected.')
@click.option('--on', 'execution_target', default=None, help='Execution node that runs this chat (see `y node list`; default/ec2 mean the orchestrator). Non-default nodes are temporarily disabled for chat dispatch. Sticky; omit to keep the chat on its current node.')
@click.option('--trace-id', default=None, help='Todo ID for todo-backed work. Precedence: explicit flag > $Y_TRACE_ID env var > unset')
@click.option('--new', 'force_new', is_flag=True, help='Force a new chat instead of resuming a role chat or reusing a same-phase worker')
@click.option('--fresh', is_flag=True, hidden=True, help='Deprecated alias of --new')
@click.option('--from-topic', default=None, hidden=True)
@click.option('--from-role', type=click.Choice(['manager', 'leader']), default=None, help="Caller role: flag > $Y_ROLE > legacy $Y_TOPIC; manager only outside a session")
@click.option('--from-chat-id', default=None, help='Caller chat ID. Precedence: explicit flag > $Y_CHAT_ID env var > unset')
@click.option('--wait', is_flag=True, help='Block until the assistant reply is ready and print it (instead of just the chat_id)')
@click.option('--wait-timeout', default=300, type=int, help='[--wait] Seconds to wait before falling back to the chat_id (default: 300)')
@click.option('--callback-phase', default=None, help='Structured dev callback marker: phase field (requires -m)')
@click.option('--callback-verdict', default=None, help='Structured dev callback marker: verdict field')
@click.option('--callback-candidate', default=None, help='Structured dev callback marker: candidate SHA field')
@click.option('--callback-evidence', default=None, help='Structured dev callback marker: evidence path field')
@click.option('--callback-worktree', default=None, help='Structured dev callback marker: worktree name field')
@click.option('--at', default=None, help="Schedule a durable wakeup instead of sending now (todo 3655): requires --chat-id and -m, incompatible with --new/--role/--skill/--wait/--image/-i/--work-dir/--on/--bot/--tier/--effort. Accepts a relative offset (+30m, +2h, +1d, +90s) or ISO 8601 (naive values are read in the configured timezone). See also `y chat wakeup list|cancel`.")
# Interactive REPL (-i mode)
@click.option('--interactive', '-i', is_flag=True, help='Open the interactive REPL')
@click.option('--latest', '-l', is_flag=True, help='[interactive] Continue from the latest chat via the active chat module list route. This can fail when the module is unavailable; use -c for an explicit chat or -m for dispatch.')
@click.option('--bot', '-b', default=None, help="Bot name to use (e.g. sonnet, opus, px). On an existing chat it switches that chat to the new bot, which must still have a connection for the chat's recorded backend; the switch applies on the chat's next run (a message sent into a running chat steers it and keeps the current bot).")
@click.option('--backend', type=click.Choice(['claude_code', 'codex', 'pi', 'agy', 'dsh']), default=None, help='Backend to pin on a new chat. Requires --new. Later turns keep the recorded backend and reject this flag.')
@click.option('--backend-version', default=None, help='Backend version to pin on a new chat (dsh only). Requires --new and an explicit --backend dsh; later turns keep the recorded version.')
@click.option('--provider', default=None, help="Provider route to pin on a new chat (a provider name from the bot's routes). Requires --new and an explicit --bot, and the route must serve the chat's backend. Later turns keep the pin.")
@click.option('--tier', type=click.Choice(['tier0', 'tier1', 'tier2', 'tier3']), default=None, help='Bot tier for tier-based selection (no filter or empty match defaults to tier2)')
@click.option('--reasoning-effort', '--effort', type=click.Choice(['low', 'medium', 'high', 'xhigh', 'max'], case_sensitive=False), default=None, help='Per-dispatch reasoning effort override')
@click.option('--prompt', '-p', default=None, help='[interactive] Run a one-off query and exit')
@click.pass_context
def chat_group(
    ctx,
    topic: Optional[str],
    from_topic: Optional[str],
    chat_id: Optional[str],
    message: Optional[str],
    images: tuple[str, ...],
    role: Optional[str],
    tag: Optional[str],
    identity: Optional[str],
    skill: Optional[str],
    work_dir: Optional[str],
    execution_target: Optional[str],
    env_values: tuple[str, ...],
    trace_id: Optional[str],
    force_new: bool,
    fresh: bool,
    from_role: Optional[str],
    from_chat_id: Optional[str],
    wait: bool,
    wait_timeout: int,
    callback_phase: Optional[str],
    callback_verdict: Optional[str],
    callback_candidate: Optional[str],
    callback_evidence: Optional[str],
    callback_worktree: Optional[str],
    at: Optional[str],
    interactive: bool,
    latest: bool,
    bot: Optional[str],
    tier: Optional[str],
    backend: Optional[str],
    provider: Optional[str],
    backend_version: Optional[str],
    reasoning_effort: Optional[str],
    prompt: Optional[str],
):
    """Chat with AI models.

    Top-level (no subcommand) supports two modes:

    \b
      Fire-and-forget (default — like the old `y notify`):
        y chat -m "..."                          new anonymous chat
        y chat --skill dev -m "impl phase: ..."  reuse a same-phase worker, or create one
        y chat --role leader -m "..."              coordinator chat
        y chat --role leader --skill review -m "." role + explicit skill
        y chat --skill dev -m "..."              anonymous chat with skill
        y chat --chat-id <id> -m "..."           continue an existing chat
        y chat --chat-id <id> -b opus -m "..."   continue it on another bot

    \b
      Interactive REPL:
        y chat -i                                new interactive chat
        y chat -i -l                             resume the latest chat
        y chat -i -c <id>                        resume a specific chat
        y chat -i -p "..."                       one-off query and exit

    \b
      Scheduled wakeup (todo 3655, a durable alternative to a tmux sleep timer):
        y chat --chat-id <id> -m "..." --at +30m       relative offset
        y chat --chat-id <id> -m "..." --at 2026-09-24T10:00
        y chat wakeup list / y chat wakeup cancel <id>

    Browse subcommands (`get`, `list`, `search`, `share`) are loaded from the
    local chat module. Runtime subcommands (`attach`, `attention`, `import`,
    `import-claude`, `import-codex`, `stop`, `wakeup`) remain built in.
    """
    if ctx.invoked_subcommand is not None:
        return

    if execution_target is not None:
        from storage.service.vm_config import ChatDispatchDisabled, ensure_chat_dispatch_allowed
        try:
            ensure_chat_dispatch_allowed(execution_target)
        except ChatDispatchDisabled as exc:
            raise click.BadParameter(str(exc), param_hint="'--on'") from exc

    callback = {
        key: value for key, value in (
            ("phase", callback_phase),
            ("verdict", callback_verdict),
            ("candidate", callback_candidate),
            ("evidence", callback_evidence),
            ("worktree", callback_worktree),
        ) if value is not None
    } or None

    launch_env = None
    if env_values:
        if at is not None or interactive or chat_id:
            raise click.UsageError("--env is only allowed for new chats, not with --at, -i or --chat-id")
        launch_env = {}
        for item in env_values:
            key, separator, value = item.partition('=')
            if not separator:
                raise click.BadParameter("expected KEY=VALUE", param_hint="'--env'")
            launch_env[key] = value
        try:
            validate_launch_env(launch_env)
        except ValueError as exc:
            raise click.BadParameter(str(exc), param_hint="'--env'") from exc

    if fresh:
        click.echo("warning: --fresh is deprecated; use --new", err=True)
    if topic is not None:
        click.echo("warning: --topic is deprecated; use --role or --skill", err=True)
        if role is None:
            role = legacy_topic_to_role(topic)
            if role is None and not skill:
                skill = topic or None
    if from_topic is not None:
        click.echo("warning: --from-topic is deprecated; use --from-role", err=True)
        if from_role is None:
            from_role = legacy_topic_to_role(from_topic)

    if at is not None:
        if message is None or chat_id is None:
            click.echo("Error: --at requires both --chat-id and -m.", err=True)
            raise SystemExit(2)
        incompatible = {
            '--new': force_new, '--role': role, '--tag': tag, '--identity': identity, '--skill': skill, '--wait': wait,
            '--image': images, '-i': interactive, '--work-dir': work_dir, '--on': execution_target,
            '--bot': bot, '--tier': tier, '--effort': reasoning_effort, '--backend': backend,
            '--backend-version': backend_version, '--provider': provider, '--callback': callback,
        }
        conflicts = [flag for flag, value in incompatible.items() if value]
        if conflicts:
            message = f"--at is incompatible with {', '.join(conflicts)}."
            if reasoning_effort:
                raise click.UsageError(message)
            click.echo(f"Error: {message}", err=True)
            raise SystemExit(2)
        _schedule_wakeup(
            message=message, chat_id=chat_id, at=at, trace_id=trace_id,
            from_role=from_role, from_chat_id=from_chat_id,
        )
        return

    if message is not None and interactive:
        click.echo("Error: -m and -i are mutually exclusive.", err=True)
        raise SystemExit(2)

    if callback and interactive:
        raise click.UsageError("--callback-* options are not allowed with -i")
    if callback and message is None:
        raise click.UsageError("--callback-* options require -m")

    if backend and (not (force_new or fresh) or chat_id or interactive or at):
        raise click.UsageError("--backend is only allowed with --new, and not with --chat-id, --at, or -i")
    if backend_version and (not (force_new or fresh) or chat_id or interactive or at):
        raise click.UsageError("--backend-version is only allowed with --new, and not with --chat-id, --at, or -i")
    if backend_version and backend != 'dsh':
        raise click.UsageError("--backend-version requires --backend dsh")
    if provider and (not (force_new or fresh) or chat_id or interactive or at):
        raise click.UsageError("--provider is only allowed with --new, and not with --chat-id, --at, or -i")
    if provider and not bot:
        raise click.UsageError("--provider requires an explicit --bot")
    if tag is not None and identity is not None:
        raise click.UsageError("--tag and --identity are aliases; provide only one")
    if tag or identity:
        if role not in (None, 'manager'):
            raise click.UsageError("--tag requires the manager role")
        if chat_id or interactive:
            raise click.UsageError("--tag is not allowed with --chat-id or -i")

    if message is not None:
        _fire_and_forget(
            message=message,
            images=images,
            role=role,
            tag=tag,
            identity=identity,
            skill=skill,
            chat_id=chat_id,
            work_dir=work_dir,
            execution_target=execution_target,
            trace_id=trace_id,
            force_new=force_new,
            fresh=fresh,
            from_role=from_role,
            from_chat_id=from_chat_id,
            bot=bot,
            bot_tier=tier,
            backend=backend,
            backend_version=backend_version,
            reasoning_effort=reasoning_effort,
            provider_route=provider,
            wait=wait,
            wait_timeout=wait_timeout,
            launch_env=launch_env,
            callback=callback,
        )
        return

    if interactive:
        _interactive(
            chat_id=chat_id, latest=latest, bot=bot, bot_tier=tier, prompt=prompt,
            reasoning_effort=reasoning_effort, work_dir=work_dir, execution_target=execution_target,
        )
        return

    click.echo("Error: pass -m <message> for fire-and-forget, or -i for the interactive REPL.", err=True)
    click.echo(ctx.get_help())
    raise SystemExit(2)


chat_group.add_command(chat_wakeup_group)
chat_group.add_command(import_chats)
chat_group.add_command(import_claude)
chat_group.add_command(import_codex)
chat_group.add_command(stop_chat)
chat_group.add_command(attach_images)
chat_group.add_command(chat_attention)
