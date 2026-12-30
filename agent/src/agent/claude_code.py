"""Convert Claude Code stream-json messages to y-agent Message DTOs,
and provide SSH helpers for detached tmux-based execution.

Claude Code `claude -p --output-format stream-json --verbose` emits one JSON
object per line with these types:
  - system  : init info (tools, model, session_id) — skipped
  - assistant: assistant message with content blocks (text, thinking, tool_use)
  - user    : tool results (tool_result content blocks)
  - result  : final summary — extracted for status

y-agent stores messages as:
  - role=assistant: content (text), reasoning_content (thinking), tool_calls list
  - role=tool: content (result string), tool name, arguments, tool_call_id
"""

import asyncio
import base64
import json
import mimetypes
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlparse
from typing import TYPE_CHECKING, Callable, Dict, List, Optional, Tuple

from loguru import logger

from storage.entity.dto import Message
from storage.util import generate_message_id, get_utc_iso8601_timestamp, get_unix_timestamp
from agent.input_ledger import InputLedger, SUBMITTED, native_input_uuid
from agent.poll_loop import PollLoop

if TYPE_CHECKING:
    from agent.detach import DetachBackendSpec


# Per-read inactivity timeout for one-shot SSH commands (`_ssh_exec`).
_SSH_EXEC_TIMEOUT_SECONDS = 60

# TCP keepalive for long-lived SSH clients. A silent model turn can exceed the
# AWS NAT idle timeout (~350s); 30s keepalive traffic keeps the tail channel up.
SSH_KEEPALIVE_SECONDS = 30


def _enable_keepalive(client) -> None:
    """Ask paramiko to send SSH keepalive packets on this client's transport."""
    client.get_transport().set_keepalive(SSH_KEEPALIVE_SECONDS)


# ---------------------------------------------------------------------------
# Stream-json message converters
# ---------------------------------------------------------------------------

_API_5XX_RESULT_RE = re.compile(r"^API Error:\s*5\d\d(?:\b|\s|$)", re.IGNORECASE)


def _is_api_5xx_error_text(value) -> bool:
    return isinstance(value, str) and bool(_API_5XX_RESULT_RE.match(value.strip()))


def _is_rate_limit_error_text(value) -> bool:
    if not isinstance(value, str):
        return False
    text = value.strip()
    if re.match(r"^API Error:\s*429\b", text, re.IGNORECASE):
        return True
    return bool(
        re.match(r"^API Error:\s*403\b", text, re.IGNORECASE)
        and re.search(r"rate[ _-]?limit|throttl|too many requests", text, re.IGNORECASE)
        and not re.search(r"invalid.*(?:key|credential)|billing|permission|access denied", text, re.IGNORECASE)
    )


def _is_retryable_api_error_text(value) -> bool:
    return _is_api_5xx_error_text(value) or _is_rate_limit_error_text(value)


def _convert_assistant(obj: Dict, tool_use_index: Dict[str, Dict]) -> Optional[Message]:
    """Convert a stream-json assistant object to a y-agent Message."""
    message = obj.get("message", {})
    content_blocks = message.get("content", [])
    model = message.get("model")
    uuid = obj.get("uuid")

    text_parts = []
    thinking_parts = []
    tool_calls = []

    for block in content_blocks:
        block_type = block.get("type")
        if block_type == "text":
            text_parts.append(block.get("text", ""))
        elif block_type == "thinking":
            thinking_parts.append(block.get("thinking", ""))
        elif block_type == "tool_use":
            tool_id = block.get("id")
            tool_name = block.get("name")
            tool_input = block.get("input", {})
            tool_use_index[tool_id] = {"name": tool_name, "input": tool_input}
            tool_calls.append({
                "id": tool_id,
                "type": "function",
                "function": {
                    "name": tool_name,
                    "arguments": json.dumps(tool_input),
                },
                "status": "approved",
            })

    content = "\n".join(text_parts)
    reasoning = "\n".join(thinking_parts) if thinking_parts else None

    if not content and not reasoning and not tool_calls:
        return None

    return Message.from_dict({
        "role": "assistant",
        "content": content,
        "reasoning_content": reasoning,
        "timestamp": get_utc_iso8601_timestamp(),
        "unix_timestamp": get_unix_timestamp(),
        "id": uuid or generate_message_id(),
        "model": model,
        "provider": "claude_code",
        "tool_calls": tool_calls if tool_calls else None,
    })


def _convert_user_tool_results(obj: Dict, tool_use_index: Dict[str, Dict]) -> List[Message]:
    """Convert a stream-json user object (tool results) to y-agent tool Messages."""
    message = obj.get("message", {})
    content_blocks = message.get("content", [])

    messages = []
    for block in content_blocks:
        if block.get("type") != "tool_result":
            continue

        tool_call_id = block.get("tool_use_id")
        result_content = block.get("content", "")

        tool_info = tool_use_index.get(tool_call_id, {})
        tool_name = tool_info.get("name")
        tool_args = tool_info.get("input")

        msg = Message.from_dict({
            "role": "tool",
            "content": result_content if isinstance(result_content, str) else json.dumps(result_content),
            "timestamp": get_utc_iso8601_timestamp(),
            "unix_timestamp": get_unix_timestamp(),
            "id": obj.get("uuid") or generate_message_id(),
            "tool": tool_name,
            "arguments": tool_args,
            "tool_call_id": tool_call_id,
        })
        messages.append(msg)

    return messages


def parse_stream_line(line: str) -> Optional[Dict]:
    """Parse a single stream-json line into a dict. Returns None on parse failure."""
    line = line.strip()
    if not line:
        return None
    try:
        return json.loads(line)
    except json.JSONDecodeError:
        return None


# ---------------------------------------------------------------------------
# Batch converters (for importing existing data)
# ---------------------------------------------------------------------------

def convert_stream_messages(stream_lines: List[str]) -> List[Message]:
    """Convert a list of stream-json lines into y-agent Messages."""
    messages: List[Message] = []
    tool_use_index: Dict[str, Dict] = {}

    for line in stream_lines:
        obj = parse_stream_line(line)
        if not obj:
            continue
        msg_type = obj.get("type")
        if msg_type == "assistant":
            msg = _convert_assistant(obj, tool_use_index)
            if msg:
                messages.append(msg)
        elif msg_type == "user":
            messages.extend(_convert_user_tool_results(obj, tool_use_index))

    for i in range(1, len(messages)):
        messages[i].parent_id = messages[i - 1].id
    return messages



def convert_history_session(jsonl_lines: List[str]) -> Tuple[List[Message], Optional[str], Optional[str]]:
    """Convert Claude Code history JSONL (from ~/.claude/projects/) into y-agent Messages.

    History JSONL differs from stream-json: each line has exactly ONE content block,
    so consecutive assistant lines must be merged into a single Message.

    Returns (messages, session_id, work_dir).
    """
    messages: List[Message] = []
    tool_use_index: Dict[str, Dict] = {}
    session_id: Optional[str] = None
    work_dir: Optional[str] = None

    # Accumulator for merging consecutive assistant lines
    pending_assistant_blocks: List[Dict] = []
    pending_assistant_model: Optional[str] = None
    pending_assistant_uuid: Optional[str] = None
    pending_assistant_ts: Optional[str] = None

    def _flush_assistant():
        """Flush accumulated assistant blocks into a single Message."""
        nonlocal pending_assistant_blocks, pending_assistant_model, pending_assistant_uuid, pending_assistant_ts
        if not pending_assistant_blocks:
            return

        text_parts = []
        thinking_parts = []
        tool_calls = []

        for block in pending_assistant_blocks:
            block_type = block.get("type")
            if block_type == "text":
                text_parts.append(block.get("text", ""))
            elif block_type == "thinking":
                thinking_parts.append(block.get("thinking", ""))
            elif block_type == "tool_use":
                tool_id = block.get("id")
                tool_name = block.get("name")
                tool_input = block.get("input", {})
                tool_use_index[tool_id] = {"name": tool_name, "input": tool_input}
                tool_calls.append({
                    "id": tool_id,
                    "type": "function",
                    "function": {
                        "name": tool_name,
                        "arguments": json.dumps(tool_input),
                    },
                    "status": "approved",
                })

        content = "\n".join(text_parts)
        reasoning = "\n".join(thinking_parts) if thinking_parts else None
        ts = pending_assistant_ts or get_utc_iso8601_timestamp()

        if not content and not reasoning and not tool_calls:
            pending_assistant_blocks = []
            pending_assistant_model = None
            pending_assistant_uuid = None
            pending_assistant_ts = None
            return

        messages.append(Message.from_dict({
            "role": "assistant",
            "content": content,
            "reasoning_content": reasoning,
            "timestamp": ts,
            "unix_timestamp": _iso_to_unix_ms(ts),
            "id": pending_assistant_uuid or generate_message_id(),
            "model": pending_assistant_model,
            "provider": "claude_code",
            "tool_calls": tool_calls if tool_calls else None,
        }))

        pending_assistant_blocks = []
        pending_assistant_model = None
        pending_assistant_uuid = None
        pending_assistant_ts = None

    for line in jsonl_lines:
        obj = parse_stream_line(line)
        if not obj:
            continue

        msg_type = obj.get("type")

        # Skip non-message types
        if msg_type in ("file-history-snapshot", "progress", "system"):
            continue
        if obj.get("isMeta") or obj.get("isSidechain"):
            continue

        # Extract metadata from first real line
        if session_id is None:
            session_id = obj.get("sessionId")
        if work_dir is None:
            work_dir = obj.get("cwd")

        if msg_type == "assistant":
            message = obj.get("message", {})
            content_blocks = message.get("content", [])
            # Set model/uuid/ts from first assistant line in a group
            if not pending_assistant_blocks:
                pending_assistant_model = message.get("model")
                pending_assistant_uuid = obj.get("uuid")
                pending_assistant_ts = obj.get("timestamp")
            pending_assistant_blocks.extend(content_blocks)

        elif msg_type == "user":
            # Flush any pending assistant before processing user
            _flush_assistant()

            message = obj.get("message", {})
            content = message.get("content", "")
            ts = obj.get("timestamp", get_utc_iso8601_timestamp())

            # Skip command/system user messages
            if isinstance(content, str) and (
                content.startswith("<command-name>") or content.startswith("<command-message>")
                or content.startswith("<local-command")
            ):
                continue

            if isinstance(content, list) and any(
                isinstance(b, dict) and b.get("type") == "tool_result" for b in content
            ):
                tool_msgs = _convert_user_tool_results(obj, tool_use_index)
                # Override timestamps from JSONL (the helper uses current time)
                unix_ts = _iso_to_unix_ms(ts)
                for tm in tool_msgs:
                    tm.timestamp = ts
                    tm.unix_timestamp = unix_ts
                messages.extend(tool_msgs)
            elif isinstance(content, str) and content.strip():
                # Strip system-injected XML tags
                cleaned = _strip_system_xml(content)
                if cleaned.strip():
                    messages.append(Message.from_dict({
                        "role": "user",
                        "content": cleaned,
                        "timestamp": ts,
                        "unix_timestamp": _iso_to_unix_ms(ts),
                        "id": obj.get("uuid") or generate_message_id(),
                    }))

    # Flush any trailing assistant blocks
    _flush_assistant()

    # Link parent_ids
    for i in range(1, len(messages)):
        messages[i].parent_id = messages[i - 1].id

    return messages, session_id, work_dir


def _iso_to_unix_ms(iso_str: str) -> int:
    """Convert ISO 8601 timestamp to unix milliseconds."""
    from datetime import datetime
    try:
        # Handle 'Z' suffix
        s = iso_str.replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        return int(dt.timestamp() * 1000)
    except (ValueError, AttributeError):
        return get_unix_timestamp()


# Regex to strip system-injected XML blocks from user content
_SYSTEM_XML_RE = re.compile(
    r"<(?:system-reminder|context|environment_details|search_results|"
    r"relevant_files|claude-md|fast_mode_info|currentDate)[^>]*>[\s\S]*?"
    r"</(?:system-reminder|context|environment_details|search_results|"
    r"relevant_files|claude-md|fast_mode_info|currentDate)>",
    re.DOTALL,
)


def _strip_system_xml(content: str) -> str:
    """Remove system-injected XML blocks from user message content."""
    return _SYSTEM_XML_RE.sub("", content).strip()


# ---------------------------------------------------------------------------
# Streaming converter (for real-time processing)
# ---------------------------------------------------------------------------

class StreamConverter:
    """Stateful line-by-line converter that links parent_ids across lines."""

    def __init__(self, last_message_id: Optional[str] = None):
        self.tool_use_index: Dict[str, Dict] = {}
        self.last_message_id = last_message_id
        self.has_usable_output = False

    def process_line(self, line: str) -> List[Message]:
        obj = parse_stream_line(line)
        if not obj:
            return []

        msg_type = obj.get("type")
        messages: List[Message] = []

        if msg_type == "assistant":
            msg = _convert_assistant(obj, self.tool_use_index)
            if not msg:
                return []
            if not msg.tool_calls and _is_retryable_api_error_text(msg.content):
                return []
            msg.parent_id = self.last_message_id
            self.last_message_id = msg.id
            self.has_usable_output = True
            messages.append(msg)
        elif msg_type == "user":
            msgs = _convert_user_tool_results(obj, self.tool_use_index)
            for msg in msgs:
                msg.parent_id = self.last_message_id
                self.last_message_id = msg.id
            if msgs:
                self.has_usable_output = True
            messages.extend(msgs)

        return messages


# ---------------------------------------------------------------------------
# SSH helper
# ---------------------------------------------------------------------------

def _parse_ssh_target(vm_name: str) -> tuple:
    """Parse 'ssh:user@host:port' or 'ssh:host' into (user, host, port)."""
    raw = vm_name[len("ssh:"):]
    user = None
    port = 22
    if "@" in raw:
        user, raw = raw.split("@", 1)
    if ":" in raw:
        host, port_str = raw.rsplit(":", 1)
        port = int(port_str)
    else:
        host = raw
    return user, host, port


def _shell_quote(s: str) -> str:
    """Shell-quote a string for safe use in a remote command."""
    return "'" + s.replace("'", "'\"'\"'") + "'"


def _claude_resume_session_id(cmd: List[str]) -> Optional[str]:
    """Return the Claude Code resume session id from `-r <id>`, if present."""
    try:
        resume_index = cmd.index("-r")
    except ValueError:
        return None
    if resume_index + 1 >= len(cmd):
        return None
    return cmd[resume_index + 1]


def _ssh_exec(client, cmd: str) -> str:
    """Execute a command via SSH and return stdout. Raises on non-zero exit.

    Drain both streams *before* waiting for the exit status. The remote command
    can only exit once it has written all of its output, and it blocks as soon
    as it fills paramiko's channel window (~2 MiB) if nothing is reading, so
    waiting for the exit status first deadlocks forever on any output larger
    than that window (see plan-2885). The read timeout turns a future stall into
    a socket.timeout the caller can handle instead of an infinite block; every
    call site here is a quick command or a bounded file read.
    """
    stdin, stdout, stderr = client.exec_command(cmd, timeout=_SSH_EXEC_TIMEOUT_SECONDS)
    output = stdout.read().decode("utf-8", errors="replace")
    err = stderr.read().decode("utf-8", errors="replace")
    exit_code = stdout.channel.recv_exit_status()
    if exit_code != 0:
        if "no server running" not in err and "session not found" not in err:
            raise RuntimeError(f"SSH command failed (exit {exit_code}): {err}")
    return output


def _stream_error_suffix(stream_error: Optional[Exception]) -> str:
    """Format a swallowed tail stream error for inclusion in a no-result error
    message, so a transient SSH channel failure is distinguishable from a
    clean process exit."""
    if stream_error is None:
        return ""
    return f" (tail stream error: {type(stream_error).__name__}: {stream_error})"


RESUME_REFUSED_MARKER = "No conversation found with session ID"
# Wrapper exit code for a turn whose stdout reader (the grep stage in
# `_claude_build_exec`) died while claude was still running. Mapped to a named
# error in `_no_result_error_message` instead of the generic startup wording.
STDOUT_READER_FAILED_EXIT = 200
# What the reader, and then `echo $EC > .exit`, print when the run dir fills up.
# It is the one reliable trace left on a full disk, so the no-result diagnosis
# reads it instead of blaming a vanished session (todo 4487).
ENOSPC_MARKER = "No space left on device"
# grep BRE for claude's per-delta progress lines, which are dropped at the source.
THINKING_TOKENS_LINE_RE = '^{"type":"system","subtype":"thinking_tokens"[,}]'

_CONTEXT_USAGE_KEYS = (
    "input_tokens", "output_tokens",
    "cache_read_input_tokens", "cache_creation_input_tokens",
)


def _is_context_usage(value) -> bool:
    if not isinstance(value, dict):
        return False
    try:
        counts = [int(value.get(key) or 0) for key in _CONTEXT_USAGE_KEYS]
    except (TypeError, ValueError):
        return False
    return any(counts)


def restore_context_usage(value):
    if value is None:
        return None
    keys = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    if isinstance(value, dict) and all(
        isinstance(value.get(key), int) and not isinstance(value[key], bool) and value[key] >= 0
        for key in keys
    ) and sum(value[key] for key in keys) > 0:
        return value
    return {"state": "unknown"}


def _observation_time(event):
    """Explicit timestamp on this assistant event, or 'conflict' when the two fields disagree.

    `event.timestamp` is the stream and transcript observation time. `message.timestamp`
    is absent on the producer shapes inspected for this change. Neither field is
    replaced with the local clock.
    """
    if not isinstance(event, dict):
        return None
    message = event.get("message") if isinstance(event.get("message"), dict) else {}
    event_ts = event.get("timestamp")
    message_ts = message.get("timestamp")
    event_ok = isinstance(event_ts, str) and bool(event_ts)
    message_ok = isinstance(message_ts, str) and bool(message_ts)
    if event_ok and message_ok and event_ts != message_ts:
        return "conflict"
    if event_ok:
        return event_ts
    if message_ok:
        return message_ts
    return None


def _bind_observation_time(previous, observed, candidate):
    """Keep the first explicit time for one request. A newer request replaces time with its own."""
    ident = observed.get("message_id")
    same = (
        isinstance(previous, dict)
        and previous.get("state") != "unknown"
        and isinstance(ident, str) and bool(ident)
        and previous.get("message_id") == ident
    )
    if same:
        observed.pop("requested_at", None)
        observed.pop("timestamp_conflict", None)
        observed.pop("timestamp_unbound", None)
        # A disagreement on any block of this request sticks. Later blocks keep
        # the counters but cannot restore or refresh a timestamp.
        if candidate == "conflict" or previous.get("timestamp_conflict"):
            observed["timestamp_conflict"] = True
        elif isinstance(previous.get("requested_at"), str) and previous.get("requested_at"):
            observed["requested_at"] = previous["requested_at"]
        else:
            observed["timestamp_unbound"] = True
        return observed
    if candidate == "conflict":
        observed["timestamp_conflict"] = True
    elif isinstance(candidate, str) and candidate:
        observed["requested_at"] = candidate
    else:
        observed["timestamp_unbound"] = True
    return observed


def reduce_context_usage(previous, event):
    observed = _context_usage_from_assistant(event)
    if observed is None:
        return previous
    if not isinstance(observed, dict) or observed.get("state") == "unknown":
        return {"state": "unknown"}
    return _bind_observation_time(previous, observed, _observation_time(event))


def _context_usage_from_assistant(event: dict):
    """Return one complete main-model request, or None for a partial event.

    A finished request repeats its usage on every content block and includes
    its cache counters. A streaming delta, and the `<synthetic>` placeholder
    emitted before the first request, carries neither a cache counter nor any
    input tokens. Side-model requests (title, memory, classification) are not
    part of this stream.
    """
    if not isinstance(event, dict) or event.get("type") != "assistant":
        return None
    message = event.get("message")
    if not isinstance(message, dict) or message.get("model") == "<synthetic>":
        return None
    # A subagent request is not the main session's live context.
    if event.get("parent_tool_use_id"):
        return None
    usage = message.get("usage")
    if not isinstance(usage, dict):
        return {"state": "unknown"}
    # Preserve missing counters instead of turning partial usage into a measured
    # request. A newer unknown request must also invalidate an older measurement.
    observed = {key: usage[key] for key in _CONTEXT_USAGE_KEYS if key in usage}
    model = message.get("model")
    if isinstance(model, str) and model:
        observed["model"] = model
    message_id = message.get("id")
    if isinstance(message_id, str) and message_id:
        observed["message_id"] = message_id
    return restore_context_usage(observed)


def _result_event_resume_refused(result_data: Optional[Dict]) -> bool:
    """Return True if the run's own `result` event says it refused the handle.

    This is the branch a real refusal actually takes, verified against the CLI
    on the VM (2.1.219). `claude -p -r <unknown-id>` does NOT die silently: it
    writes a full stream-json result event to stdout and exits 1 —

        {"type":"result","subtype":"error_during_execution","is_error":true,
         "num_turns":0,"session_id":"<the refused id>", ...,
         "errors":["No conversation found with session ID: <the refused id>"]}

    Note what is missing: there is no `result` key, so the worker's error text
    falls back to the bare "Claude Code exited with an error." That is the exact
    symptom the wedged chats showed, and because `result_data` is set, the
    no-result branch (and its `_resume_refused` stderr probe) is never reached —
    which is why the first cut of this heal could not fire at all.

    Read from the structured `errors` list only, never from `result` or the
    stdout text: `errors` is the CLI's own, while `result` carries model-authored
    prose that could quote the marker (a chat debugging *this* feature would).
    Also gated on `is_error`: a run that recovered on its own reports a usable
    session id, and that id must be persisted rather than dropped.

    Fails safe when the shape or the wording changes: a missing/renamed `errors`
    list, or a reworded message, returns False and the chat keeps its handle for
    one more wedged turn — the cost the reviews accepted over a false positive.
    """
    if not isinstance(result_data, dict) or not result_data.get("is_error"):
        return False
    errors = result_data.get("errors")
    if not isinstance(errors, list):
        return False
    return any(isinstance(e, str) and RESUME_REFUSED_MARKER in e for e in errors)


def _resume_refused(client, chat_id: str) -> bool:
    """Return True if the CLI's stderr says it refused the recorded session id.

    The stderr fallback for the no-result branch. A refusal also prints
    "No conversation found with session ID: <id>" to stderr, which the detach
    launcher redirects to `/tmp/cc-<chat_id>.stderr`, so this catches a refusal
    that produced no stdout result event at all (a CLI version that dies before
    writing one, or a result event lost to a tail failure).
    `_result_event_resume_refused` handles the shape today's CLI actually emits.

    That file holds only the current run's stderr, so a marker found here is
    always this run's. `_start_detached_tmux` deletes `.stderr` before preflight,
    including when the work dir is missing, and the launch redirect creates it
    again only if the CLI actually starts. A missing-cwd or wrapper failure
    therefore has no stderr to probe and cannot inherit the previous run.

    Together with `_result_event_resume_refused` these are the ONLY affirmative
    signals that a resume handle is unusable. The worker clears
    `chat.external_id` on them (see `_apply_completion_metadata`), and every
    other signal available at this point is ambiguous. Which branch those
    ambiguous failures land in is *not* a reliable divide, so never infer one
    from the other — assuming it is what made the first cut of this heal
    unreachable. Probed live against 2.1.219: a bad `--model` produces an error
    result event (with `errors: null`), i.e. the same branch as a refusal, while a
    missing binary or a node OOM produces no result event at all
    ("exited before producing output: process exited with code N"). Bad
    credentials can do either, depending on how far startup gets. What separates
    a refusal from all of them is only the marker itself, in a CLI-authored
    field. Inferring a refusal from a branch or an exit code would drop the
    handle of every chat that takes a turn during an unrelated CLI-level outage —
    the exact mass context loss todo 2930 is repairing.

    Fails safe in every direction: an SSH or read error, a missing or empty
    stderr file, unrelated stderr, or a marker that has scrolled out of the
    4000-byte window all return False. An undetected refusal costs one wedged
    turn (today's behavior); a false positive would cost a live session.
    """
    stderr_file = f"/tmp/cc-{chat_id}.stderr"
    try:
        # `|| true` so a missing stderr file reads as "no refusal" instead of a
        # non-zero exit that _ssh_exec would raise on.
        tail = _ssh_exec(client, f"tail -c 4000 {_shell_quote(stderr_file)} 2>/dev/null || true")
    except Exception as e:
        logger.warning("resume-refusal probe failed for chat {}: {}", chat_id, e)
        return False
    return RESUME_REFUSED_MARKER in tail


def _resume_refused_message(backend: str, suffix: str = "") -> str:
    """The user-visible text for a refused resume, shared by both branches.

    Same cause either way, so same wording: name the refusal and say the handle
    is being dropped, so the reader knows the next turn recovers by itself
    instead of wedging again.
    """
    return (
        f"{backend} refused the recorded session id (no conversation found with it "
        f"under this work dir). The session handle is dropped, so the next turn "
        f"starts a fresh session.{suffix}"
    )


def _read_attempt_stderr_tail(client, chat_id: str, limit: int = 4000) -> str:
    """Best-effort tail of this attempt's stderr, for the no-result classifier.

    The attempt's stderr is reset before every launch, so anything here belongs
    to the turn that just ended. A read failure is simply "no evidence".
    """
    try:
        return _ssh_exec(client, f"tail -c {int(limit)} /tmp/cc-{chat_id}.stderr 2>/dev/null")
    except Exception:
        return ""


def _classify_no_result_message(backend: str, chat_id: str, exit_raw: str,
                                stderr_text: str = "", session_alive: Optional[bool] = None,
                                suffix: str = "") -> str:
    """Pure: map the exit record and stderr tail to the user-visible message.

    An absent/empty exit record plus an ENOSPC line is disk exhaustion that also
    swallowed the exit write, not a vanished session. The reserved reader-exit
    code keeps naming the reader and adds the same cause (todo 4487).
    """
    generic = (
        f"{backend} exited before producing output — likely a session resume "
        f"failure or startup error.{suffix}"
    )
    no_space = ENOSPC_MARKER in (stderr_text or "")
    if not exit_raw:
        if no_space:
            return (
                f"{backend} exited before producing output: the execution node's /tmp ran out "
                f"of space ({ENOSPC_MARKER}), so /tmp/cc-{chat_id}.exit could not be written. "
                f"The turn ended because the disk was full.{suffix}"
            )
        if session_alive is False:
            return (
                f"{backend}: tmux session vanished without exit status: "
                f"wrapper or tmux server killed externally.{suffix}"
            )
        return generic
    try:
        code = int(exit_raw)
    except ValueError:
        return generic

    if code == 143:
        return (
            f"{backend} exited before producing output: terminated by SIGTERM "
            f"(15) — likely killed by an external reaper/OOM, not a resume failure.{suffix}"
        )
    if code == 137:
        return (
            f"{backend} exited before producing output: terminated by SIGKILL "
            f"(9) — likely killed by an external reaper/OOM, not a resume failure.{suffix}"
        )
    if code == STDOUT_READER_FAILED_EXIT:
        if no_space:
            return (
                f"{backend} exited before producing output: its stdout reader died mid-turn "
                f"because the execution node's /tmp ran out of space ({ENOSPC_MARKER}). The `grep` "
                f"stage writing /tmp/cc-{chat_id}.stdout stopped reading, so the turn was ended "
                f"instead of being left to the hard timeout.{suffix}"
            )
        return (
            f"{backend} exited before producing output: its stdout reader died mid-turn. "
            f"The `grep` stage writing /tmp/cc-{chat_id}.stdout stopped reading (for "
            f"example /tmp filled up), so the turn was ended instead of being left to "
            f"the hard timeout.{suffix}"
        )
    if code != 0:
        return (
            f"{backend} exited before producing output: process exited with code "
            f"{code} — likely a startup or resume error.{suffix}"
        )
    return generic


def _no_result_error_message(client, chat_id: str, backend: str, stream_error: Optional[Exception] = None,
                             resume_refused: bool = False, node=None) -> str:
    """Gather SSH evidence for a session that ended without a final result event.

    The detach launcher writes the subprocess exit code to
    `/tmp/cc-<chat_id>.exit` (`echo $EC > exit_file`). That code tells us *why*
    the process is gone — e.g. a SIGTERM/SIGKILL from an external reaper or the
    OOM killer (a common false alarm previously mis-reported as a resume
    failure) vs. a genuine startup/resume error. An absent or empty exit record
    is not automatically a vanished session: on a full run dir the write itself
    fails, so the stderr tail is read for ENOSPC evidence.
    `_classify_no_result_message` owns the wording and the fallbacks.

    `resume_refused` (from `_resume_refused`) beats the exit code: it names the
    actual cause instead of leaving the reader to guess, and it tells them the
    handle is being dropped rather than retried.
    """
    suffix = _stream_error_suffix(stream_error)
    if resume_refused:
        return _resume_refused_message(backend, suffix)
    exit_file = f"/tmp/cc-{chat_id}.exit"
    try:
        # A missing record is the same evidence as an empty one. `|| true`
        # keeps cat's own nonzero status from reading as an SSH failure, while
        # a real transport failure still raises from exec_command.
        raw = _ssh_exec(client, f"cat {_shell_quote(exit_file)} 2>/dev/null || true").strip()
    except Exception as e:
        return (
            f"{backend} exited before producing output: exit status unreadable "
            f"(ssh error: {type(e).__name__}: {e}).{suffix}"
        )
    stderr_text = ""
    if not raw or raw == str(STDOUT_READER_FAILED_EXIT):
        stderr_text = _read_attempt_stderr_tail(client, chat_id)
    session_alive = None
    if not raw:
        session_alive = _tmux_session_alive(client, chat_id, node=node)
    return _classify_no_result_message(
        backend, chat_id, raw, stderr_text, session_alive, suffix,
    )


def _tmux_session_alive(client, chat_id: str, node=None) -> bool:
    """Return True if the detached tmux session `cc-<chat_id>` still exists.

    Gates the no-result death report: the SSH tail stream can end while the
    backend process is alive and mid-turn (e.g. a transient disturbance at a
    Lambda handoff), and a false death report lets the next turn's stale
    cleanup kill the healthy session. On SSH errors assume alive so the
    monitor resumes instead of declaring death (HARD_TIMEOUT_SECONDS bounds
    the retries).
    """
    from agent.detach import _tmux_alive_cmd

    cmd = f"{_tmux_alive_cmd(chat_id, node=node)} && echo alive || echo dead"
    try:
        return _ssh_exec(client, cmd).strip() == "alive"
    except Exception as e:
        logger.warning("tmux liveness check failed for chat {}: {}", chat_id, e)
        return True


def _kill_and_verify_cmd(chat_id: str, node=None) -> str:
    """Marker + kill + cleanup, then a tmux liveness check.

    `.killed` is written before the kill, and stdin/exit/MCP cleanup always
    runs. `_tmux_kill_cmd` now also reaps the pane's process group, so its exit
    code carries the real teardown result: print `gone` only when that command
    exited 0 (no surviving process group) and `cc-<chat_id>` is absent. A
    session that is absent while a captured group still lives, or a failed
    kill command, prints `alive` so the caller retries instead of starting a
    second process beside the orphan (todo 4472).
    """
    from agent.detach import _tmux_alive_cmd, _tmux_kill_cmd
    from agent.mcp.staging import cleanup_command

    return (
        f"touch /tmp/cc-{chat_id}.killed && {_tmux_kill_cmd(chat_id, node=node)}; "
        f"_KRC=$?; "
        f"rm -f /tmp/cc-{chat_id}.stdin /tmp/cc-{chat_id}.exit 2>/dev/null; "
        + cleanup_command(chat_id)
        + f"; {_tmux_alive_cmd(chat_id, node=node)} && echo alive || "
        f'{{ [ "$_KRC" -eq 0 ] && echo gone || echo alive; }}'
    )


def _output_last_line(output: str) -> str:
    lines = (output or "").splitlines()
    return lines[-1] if lines else ""


def _connect_fresh_client(node):
    """Open a one-shot SSH client for a kill retry. Caller closes it."""
    from agent.chat_target import open_owned_client

    return open_owned_client(node)


def _kill_session_marking_self_killed(client, chat_id: str, node=None) -> bool:
    """Tear down the detached tmux session for a self-initiated kill (steer
    or interrupt), marking it as self-killed first.

    Returns True only when the remote command's last line is exactly `gone`.
    An exception or any other output is a warning and, when `node` is given,
    one retry on a fresh client. A failed retry is logged at error and
    returns False. The caller's client is never closed: other tails may share it.
    """
    cmd = _kill_and_verify_cmd(chat_id, node=node)
    try:
        output = _ssh_exec(client, cmd)
    except Exception as exc:
        logger.warning("self-kill command failed for chat {}: {}", chat_id, exc)
    else:
        if _output_last_line(output) == "gone":
            return True
        logger.warning(
            "self-kill not verified for chat {}: last line {!r}",
            chat_id, _output_last_line(output),
        )

    if node is None:
        return False

    fresh = None
    try:
        fresh = _connect_fresh_client(node)
        output = _ssh_exec(fresh, cmd)
        if _output_last_line(output) == "gone":
            return True
    except Exception as exc:
        logger.error("self-kill retry failed for chat {}: {}", chat_id, exc)
        return False
    finally:
        if fresh is not None:
            from agent.chat_target import close_owned_client

            close_owned_client(fresh)
    logger.error("self-kill retry not verified for chat {}", chat_id)
    return False


def _consume_self_kill_sentinel(client, chat_id: str) -> bool:
    """Check for and clear the sentinel written by
    `_kill_session_marking_self_killed`.

    Returns True if the session that just produced no result was torn down
    by us, not by an external crash — the no-result branch should resume
    monitoring instead of reporting a death.
    """
    sentinel = f"/tmp/cc-{chat_id}.killed"
    try:
        raw = _ssh_exec(
            client,
            f"test -f {_shell_quote(sentinel)} && echo yes; rm -f {_shell_quote(sentinel)} 2>/dev/null",
        ).strip()
    except Exception:
        return False
    return raw == "yes"


def _pkill_tail_cmd(chat_id: str) -> str:
    """Build a pkill that matches only the remote tail readers of the stdout
    file. The pattern is anchored to the tail cmdline (`tail -n +N -f
    /tmp/cc-<chat_id>.stdout`): the old unanchored `tail.*cc-<chat_id>.stdout`
    form also matched the tmux wrapper shell (its cmdline contains the whole
    `tail ... | <backend> > ....stdout` pipeline), so firing it would kill the
    live turn.
    """
    pattern = f"^tail -n .* -f /tmp/cc-{chat_id}\\.stdout"
    return f"pkill -f {_shell_quote(pattern)} 2>/dev/null"


def _build_tail_cmd(stdout_file: str, exit_file: str, offset: int, node=None) -> str:
    """Build the remote tail + watcher command for tailing a detached turn.

    Follow until the exit file appears or two ten-second probes find no session.
    Check the tail pid each pass so killing the reader leaves no orphan watcher.
    The final second lets tail drain output before it is stopped.
    """
    from agent.detach import _tmux_alive_cmd

    chat_id = Path(stdout_file).name.removeprefix("cc-").removesuffix(".stdout")
    return (
        f"tail -n +{offset + 1} -f {_shell_quote(stdout_file)} & TAIL_PID=$!; "
        f"(MISSES=0; TICKS=0; while ! test -f {_shell_quote(exit_file)}; do "
        f"kill -0 $TAIL_PID 2>/dev/null || exit; "
        f"if test $TICKS -eq 0; then "
        f"if {_tmux_alive_cmd(chat_id, node=node)}; then MISSES=0; "
        f"else MISSES=$((MISSES + 1)); fi; "
        f"test $MISSES -lt 2 || break; fi; "
        f"TICKS=$(((TICKS + 1) % 5)); sleep 2; done; "
        f"sleep 1; kill $TAIL_PID 2>/dev/null) & "
        f"wait $TAIL_PID 2>/dev/null"
    )


# ---------------------------------------------------------------------------
# Detached SSH runner (tmux-based, for Lambda timeout resilience)
# ---------------------------------------------------------------------------

def _claude_image_block(image_path: str, client=None) -> Dict:
    if isinstance(image_path, str) and image_path.startswith("s3://"):
        data, media_type = _read_s3_image_for_claude(image_path)
        return {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": media_type,
                "data": data,
            },
        }

    path = Path(image_path).expanduser()
    media_type = mimetypes.guess_type(str(path))[0] or "image/jpeg"
    if path.exists():
        data = base64.b64encode(path.read_bytes()).decode("ascii")
    elif client is not None:
        data = _ssh_exec(client, f"base64 -w0 {_shell_quote(str(path))}").strip()
    else:
        data = base64.b64encode(path.read_bytes()).decode("ascii")
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": media_type,
            "data": data,
        },
    }


def _read_s3_image_for_claude(uri: str) -> tuple[str, str]:
    parsed = urlparse(uri)
    if parsed.scheme != "s3" or not parsed.netloc or not parsed.path.lstrip("/"):
        raise ValueError(f"invalid s3 image uri: {uri}")
    key = parsed.path.lstrip("/")

    import boto3

    obj = boto3.client("s3").get_object(Bucket=parsed.netloc, Key=key)
    body = obj["Body"].read()
    media_type = obj.get("ContentType") or mimetypes.guess_type(Path(key).name)[0] or "image/jpeg"
    return base64.b64encode(body).decode("ascii"), media_type


def _claude_write_stdin(client, chat_id: str, prompt: str, images: Optional[List[str]] = None,
                        input_uuid: Optional[str] = None) -> None:
    """Write the prompt to /tmp/cc-<chat_id>.stdin as stream-json via SFTP.

    `input_uuid` is the launch input's native identity: the CLI echoes it back
    as `command_lifecycle.command_uuid`, and emits no lifecycle events at all
    for an input sent without one (see `agent.input_ledger`).
    """
    content = [{"type": "text", "text": prompt}]
    for image_path in images or []:
        content.append(_claude_image_block(image_path, client))

    payload = json.dumps({
        "type": "user",
        "uuid": input_uuid or native_input_uuid(chat_id, "launch"),
        "message": {
            "role": "user",
            "content": content,
        },
    }) + "\n"
    sftp = client.open_sftp()
    try:
        with sftp.open(f"/tmp/cc-{chat_id}.stdin", "w") as f:
            f.write(payload)
    finally:
        sftp.close()


def _claude_build_exec(cmd: List[str], chat_id: str, prompt: str, images: Optional[List[str]] = None) -> str:
    """Build `tail -f <stdin> | claude -p --input-format stream-json ... | grep -v thinking_tokens`."""
    full_cmd = cmd + ["--input-format", "stream-json"]
    claude_cmd = " ".join(_shell_quote(c) for c in full_cmd)
    stdin_file = f"/tmp/cc-{chat_id}.stdin"
    ec_file = _shell_quote(f"/tmp/cc-{chat_id}.claude-ec")
    stdin_tail_pattern = _shell_quote(f"^tail -f -n \\+1 /tmp/cc-{chat_id}\\.stdin$")
    # claude emits one system/thinking_tokens line per thinking delta and nothing
    # reads them (todo 4145). The VM shell is not bash, so claude's own status
    # goes through a file instead of PIPESTATUS; the subshell exits with it.
    # claude's end is recorded before the pipe closes, so the reader exiting
    # while that file is absent means it died mid-turn (e.g. ENOSPC on /tmp):
    # end the turn with a reserved code instead of leaving claude idle for the
    # hard timeout (todo 4451). `wait` is unusable here because bash waits on
    # the whole pipeline; `kill -0` on the backgrounded pipeline's last pid
    # behaves the same in bash and zsh.
    exec_cmd = (
        f"( rm -f {ec_file}; "
        f"( tail -f -n +1 {_shell_quote(stdin_file)} | {claude_cmd}; echo $? > {ec_file} ) "
        f"| grep --line-buffered -v {_shell_quote(THINKING_TOKENS_LINE_RE)} & _y_grep=$!; "
        "while kill -0 $_y_grep 2>/dev/null; do sleep 0.2; done; "
        f"_y_n=0; while [ ! -f {ec_file} ] && [ $_y_n -lt 10 ]; do _y_n=$((_y_n + 1)); sleep 0.1; done; "
        f"_y_ec=$(cat {ec_file} 2>/dev/null); rm -f {ec_file}; "
        'if [ -n "$_y_ec" ]; then exit "$_y_ec"; fi; '
        f"pkill -f {stdin_tail_pattern} 2>/dev/null; "
        f"exit {STDOUT_READER_FAILED_EXIT} )"
    )

    resume_session_id = _claude_resume_session_id(cmd)
    if not resume_session_id:
        return exec_cmd

    # Claude cleanupPeriodDays can prune old sessions; backup-sessions.sh keeps copies.
    restore_snippet = (
        f"_y_sid={_shell_quote(resume_session_id)}; "
        "_y_src=$(find /Users/roy/luohy15/lifelog/sessions/claude-code/projects "
        "-maxdepth 2 -type f -name \"$_y_sid.jsonl\" -print -quit 2>/dev/null); "
        "if [ -f \"$_y_src\" ]; then "
        "_y_proj=$(basename \"$(dirname \"$_y_src\")\"); "
        "_y_dst=\"$HOME/.claude/projects/$_y_proj/$_y_sid.jsonl\"; "
        "if [ ! -f \"$_y_dst\" ]; then "
        "mkdir -p \"$(dirname \"$_y_dst\")\"; cp -p \"$_y_src\" \"$_y_dst\"; touch \"$_y_dst\"; "
        "fi; fi; "
    )
    return restore_snippet + exec_cmd


def _claude_parse_initial(obj: Dict) -> Optional[str]:
    if obj.get("type") == "system":
        return obj.get("session_id")
    return None


def _claude_spec(input_uuid: Optional[str] = None, mcp_material=None,
                 kernel_version_root: Optional[str] = None) -> "DetachBackendSpec":
    from agent.detach import DetachBackendSpec

    spec: Optional[DetachBackendSpec] = None

    def setup(client, chat_id, prompt, images):
        _claude_write_stdin(client, chat_id, prompt, images, input_uuid=input_uuid)
        if mcp_material is not None:
            from agent.mcp.staging import stage_remote
            try:
                # One launch owns its staging root: record the exact path on the
                # spec so the wrapper trap and every cleanup path remove only
                # that path (todo 4529).
                spec.staging_root = stage_remote(
                    client, {**mcp_material.summary, "chat_id": chat_id}, mcp_material.context,
                )
            except Exception as exc:
                logger.warning(
                    "MCP private staging unavailable for chat {}: {}; continuing with built-in tools",
                    chat_id, exc,
                )
                from agent.mcp.launch import end
                end(mcp_material)
                mcp_material.warning = "MCP private staging failed. Built-in tools remain available; retry the session."

    def build_exec(cmd, chat_id, prompt, images):
        cmd = list(cmd)
        if "--strict-mcp-config" not in cmd:
            cmd.append("--strict-mcp-config")
        root = spec.staging_root
        cmd.extend(["--mcp-config", f"{root}/config.json" if root else '{"mcpServers":{}}'])
        return _claude_build_exec(cmd, chat_id, prompt, images)

    def cleanup():
        root = spec.staging_root
        return f'rm -rf -- {_shell_quote(root)}' if root else ':'

    spec = DetachBackendSpec(
        setup=setup,
        build_exec=build_exec,
        cleanup=cleanup,
        parse_initial=_claude_parse_initial,
        upload_images=False,
        kernel_version_root=kernel_version_root,
    )
    return spec


async def start_detached_ssh(
    cmd: List[str],
    prompt: str,
    cwd: Optional[str],
    chat_id: str,
    node,
    env: Optional[Dict[str, str]] = None,
    images: Optional[List[str]] = None,
    ssh_client=None,
    input_uuid: Optional[str] = None,
    mcp_material=None,
    unset_env: Optional[List[str]] = None,
    kernel_version_root: Optional[str] = None,
    skill: Optional[str] = None,
    loaded_skill_sha: Optional[str] = None,
    resume: bool = False,
    agents_view: Optional[str] = None,
    skill_sha_out: Optional[Dict[str, str]] = None,
) -> Optional[str]:
    """Start `claude -p` in a detached tmux session on remote host.

    If `ssh_client` is provided, reuses that connection (from a pool); otherwise
    creates and closes its own connection. Prompt is written via SFTP to a
    stream-json stdin file and piped through `tail -f` into claude. stdout /
    stderr are redirected to `/tmp/cc-<chat_id>.*` files.

    Returns the session_id parsed from the initial `system` event, else None.
    None is also returned when the work dir is missing and tmux was never
    started.
    """
    from agent.detach import _start_detached_tmux
    return await _start_detached_tmux(
        cmd=cmd,
        prompt=prompt,
        cwd=cwd,
        chat_id=chat_id,
        node=node,
        spec=_claude_spec(input_uuid, mcp_material,
                          kernel_version_root=kernel_version_root),
        env=env,
        images=images,
        ssh_client=ssh_client,
        unset_env=unset_env,
        skill=skill,
        loaded_skill_sha=loaded_skill_sha,
        resume=resume,
        agents_view=agents_view,
        skill_sha_out=skill_sha_out,
    )


async def tail_ssh_output(
    chat_id: str,
    node,
    offset: int = 0,
    last_message_id: Optional[str] = None,
    message_callback: Optional[Callable[[Message], None]] = None,
    check_interrupted_fn: Optional[Callable[[], bool]] = None,
    check_deadline_fn: Optional[Callable[[], bool]] = None,
    ssh_client=None,
    check_steer_fn: Optional[Callable[[], List[Tuple[str, str, list]]]] = None,
    input_ledger: Optional[InputLedger] = None,
    pending_result: Optional[dict] = None,
    pending_context_usage: Optional[dict] = None,
    launch_input_uuid: Optional[str] = None,
) -> dict:
    """Tail a detached claude-code process's stdout file via SSH.

    If ssh_client is provided, reuses that connection (from a pool).
    Otherwise creates and closes its own connection.

    `input_ledger` carries this run's native input delivery state (see
    `agent.input_ledger`), seeded by the caller from the process record so a
    Lambda handoff neither re-writes a submitted input nor forgets one already
    answered. It is mutated in place and returned in `delivery_states` /
    `input_groups`.

    Returns dict with:
      - offset: new line offset
      - last_message_id: last processed message id
      - session_id: claude code session id (if found)
      - is_done: True if process exited
      - result_data: the "result" stream-json object (if process completed)
      - status: "completed" | "error" | "interrupted" | "monitoring"
      - delivery_states / input_groups: the input ledger, for the next invocation
    """
    owns_client = ssh_client is None
    if owns_client:
        from agent.chat_target import open_owned_client

        ssh_client = open_owned_client(node)

    client = ssh_client
    stdin_file = f"/tmp/cc-{chat_id}.stdin"
    stdout_file = f"/tmp/cc-{chat_id}.stdout"
    exit_file = f"/tmp/cc-{chat_id}.exit"

    converter = StreamConverter(last_message_id=last_message_id)
    ledger = input_ledger if input_ledger is not None else InputLedger(chat_id)
    result_data = pending_result
    # Latest complete main-model request seen by any tail of this run. A Lambda
    # handoff resumes from the saved line offset, so the finishing invocation
    # may not see it again; result.usage only carries the launch total.
    context_usage = restore_context_usage(pending_context_usage)
    session_id = None
    launch_model = result_data.get("model") if isinstance(result_data, dict) else None
    if not isinstance(launch_model, str):
        launch_model = None
    current_offset = offset
    stream_error = None
    # Guards the race between a live steer write and turn-end teardown: both
    # _on_steer_detached and _kill_tmux fire independent fire-and-forget SSH
    # commands against the same tmux session/stdin file, so without a shared
    # lock a steer write can land after the session is already killed and
    # silently no-op (see plan-2662-steer-race.md).
    steer_lock = threading.RLock()
    torn_down = False
    reader_stop = threading.Event()
    # True only after a self-kill whose remote check printed `gone`. An
    # interrupt whose kill did not verify must not be reported as done.
    interrupt_kill_verified = False

    try:
        # tail from offset, follow until exit file appears or deadline/interrupt
        tail_cmd = _build_tail_cmd(stdout_file, exit_file, offset, node=node)

        stdin_ch, stdout_ch, stderr_ch = client.exec_command(tail_cmd)

        def _kill_detached():
            nonlocal torn_down, interrupt_kill_verified
            logger.info("interrupt watchdog (detached): killing tmux session cc-{}", chat_id)
            with steer_lock:
                torn_down = True
                if _kill_session_marking_self_killed(client, chat_id, node=node):
                    interrupt_kill_verified = True
                try:
                    stdout_ch.channel.close()
                except Exception:
                    pass

        def _write_steer(text, msg_id, images=None) -> bool:
            """Append a steer message to the remote stdin pipe.

            A zero exit status means the bytes reached the file, nothing more:
            the message is recorded as *submitted*, and only the CLI's own
            `command_lifecycle` events promote it to acknowledged/completed.
            Must be called while holding steer_lock.
            """
            content = [{"type": "text", "text": text}]
            for image_path in images or []:
                content.append(_claude_image_block(image_path, client))
            input_uuid = native_input_uuid(chat_id, msg_id)
            payload = json.dumps({
                "type": "user",
                "uuid": input_uuid,
                "message": {
                    "role": "user",
                    "content": content,
                },
            })
            _, write_stdout, _ = client.exec_command(
                f"printf '%s\\n' {_shell_quote(payload)} >> {_shell_quote(stdin_file)}"
            )
            exit_code = write_stdout.channel.recv_exit_status()
            if exit_code != 0:
                return False
            converter.last_message_id = msg_id
            ledger.mark_submitted(input_uuid, [msg_id])
            return True

        def _on_steer_detached(text, msg_id, images=None) -> bool:
            with steer_lock:
                if torn_down or reader_stop.is_set():
                    return False
                return _write_steer(text, msg_id, images)

        poll = PollLoop(
            check_interrupted_fn=check_interrupted_fn,
            on_interrupt=_kill_detached,
            check_steer_fn=check_steer_fn,
            on_steer=_on_steer_detached,
        )
        poll.start()

        def _teardown_locked(self_killed: bool = False):
            """Kill the tmux session. Must be called while holding steer_lock.

            Teardown submits no new work: it used to drain check_steer_fn and
            printf one last message in before the kill, and count that write as
            delivery even though the CLI was about to die unread. An input that
            is not written here stays pending and is picked up by the locked
            closeout instead.
            """
            nonlocal torn_down, interrupt_kill_verified
            torn_down = True
            if self_killed:
                if _kill_session_marking_self_killed(client, chat_id, node=node):
                    interrupt_kill_verified = True
            else:
                try:
                    from agent.detach import _tmux_kill_cmd
                    client.exec_command(_tmux_kill_cmd(chat_id, node=node))
                    client.exec_command(f"rm -f /tmp/cc-{chat_id}.stdin /tmp/cc-{chat_id}.exit 2>/dev/null")
                except Exception:
                    pass
            try:
                stdout_ch.channel.close()
            except Exception:
                pass

        def _kill_tmux(self_killed: bool = False):
            """Tear down the tmux session at turn end.

            `self_killed=True` is the interrupt path: it must mark the
            sentinel before killing (same as the watchdog's _kill_detached),
            so a subsequent no-result check can't mistake our own teardown
            for a crash. `self_killed=False` (default) is the normal
            result-completion path: the turn already produced result_data,
            so no no-result branch will run for it and no sentinel is
            needed.
            """
            with steer_lock:
                _teardown_locked(self_killed)

        def _try_finish_turn() -> bool:
            """Tear down only once no written input still owes a response.

            A `result` event is a native turn boundary, not the end of the
            process: the CLI keeps reading its stdin pipe and starts a fresh
            turn for anything still queued. Killing at the first result is what
            loses an input that was read (or was about to be) in that instant,
            so teardown waits for every submitted/acknowledged input to reach a
            terminal `command_lifecycle` state. The decision is taken under the
            steer lock, so no write can slip in behind it.

            Missing lifecycle events never authorize write-confirmation
            fallback: submitted inputs remain outstanding.
            """
            with steer_lock:
                if reader_stop.is_set() or ledger.outstanding():
                    return False
                _teardown_locked()
                return True

        def _read_lines():
            nonlocal result_data, context_usage, session_id, launch_model, current_offset, stream_error
            # The stdout tail used to call check_interrupted_fn on every line.
            # A thinking-heavy session emits tens of thousands of lines, and
            # each call reads the chat row. PollLoop still kills within 2s;
            # this check stays immediate on the first line, then at most once
            # per second, so the reader-thread self-kill path remains valid.
            last_interrupt_check = None
            try:
                if result_data is not None and not ledger.outstanding() and _try_finish_turn():
                    return None
                for raw_line in stdout_ch:
                    if reader_stop.is_set():
                        return "deadline"
                    if check_interrupted_fn:
                        now = time.monotonic()
                        if last_interrupt_check is None or now - last_interrupt_check >= 1.0:
                            last_interrupt_check = now
                            if check_interrupted_fn():
                                _kill_tmux(self_killed=True)
                                return "interrupted"

                    if check_deadline_fn and check_deadline_fn():
                        try:
                            client.exec_command(_pkill_tail_cmd(chat_id))
                        except Exception:
                            pass
                        stdout_ch.channel.close()
                        return "deadline"

                    line = raw_line.strip() if isinstance(raw_line, str) else raw_line.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue

                    current_offset += 1

                    obj = parse_stream_line(line)
                    if not obj:
                        continue

                    if obj.get("type") == "system":
                        session_id = obj.get("session_id")
                        if obj.get("subtype") == "init" and isinstance(obj.get("model"), str):
                            launch_model = obj.get("model")
                        continue
                    if obj.get("type") == "assistant":
                        # Record and fall through. The converter below is what
                        # persists the assistant text, thinking, and tool call.
                        context_usage = reduce_context_usage(context_usage, obj)
                    if obj.get("type") == "command_lifecycle":
                        with steer_lock:
                            launch_ids = ledger.groups.get(launch_input_uuid, [])
                            dropped_launch = (
                                obj.get("command_uuid") == launch_input_uuid
                                and obj.get("state") in ("completed", "cancelled", "discarded", "refused")
                                and result_data is None and launch_ids
                                and all(ledger.state_of(mid) == SUBMITTED for mid in launch_ids)
                            )
                            # A newly started command needs a result from that
                            # turn, not a result cached from an earlier turn.
                            # Folded inputs complete before their turn's result.
                            if (obj.get("state") == "started"
                                    and obj.get("command_uuid") in ledger.groups):
                                result_data = None
                            ledger.observe_lifecycle(obj)
                            if dropped_launch:
                                # A lone terminal launch event means no turn ran.
                                # ACKNOWLEDGED survives handoffs; folded steers
                                # may legitimately complete without their own start.
                                result_data = {
                                    "is_error": True,
                                    "result": "Claude Code dropped the launch input as already processed (duplicate input uuid); no turn ran",
                                }
                                _teardown_locked()
                                return "dropped_launch"
                            if result_data is not None and _try_finish_turn():
                                return None
                        continue
                    if obj.get("type") == "result":
                        # Keep the newest result: a run that answers several
                        # queued inputs emits one per native turn, and the
                        # monitor persists metadata from the last.
                        result_data = obj
                        if launch_model and "model" not in result_data:
                            result_data = {**result_data, "model": launch_model}
                        if _try_finish_turn():
                            return None
                        continue

                    if message_callback:
                        for msg in converter.process_line(line):
                            message_callback(msg)
            except (OSError, EOFError, Exception) as e:
                if check_interrupted_fn and check_interrupted_fn():
                    return "interrupted"
                if not isinstance(e, (OSError, EOFError)):
                    raise
                stream_error = e

            if check_interrupted_fn and check_interrupted_fn():
                return "interrupted"

            return None

        loop = asyncio.get_event_loop()
        cancelled = False
        reader = loop.run_in_executor(None, _read_lines)
        try:
            exit_reason = await asyncio.shield(reader)
        except asyncio.CancelledError:
            logger.info("tail_ssh_output cancelled: chat_id={} offset={}", chat_id, current_offset)
            reader_stop.set()
            try:
                stdout_ch.channel.close()
            except Exception:
                pass
            cancelled = True
            reader_stop.set()
            # Closing a channel does not stop a buffered-line callback. Join
            # the shielded reader before checkpointing its offset and ledger.
            while not reader.done():
                try:
                    await asyncio.shield(reader)
                except asyncio.CancelledError:
                    continue
            reader.result()

        poll.stop(timeout=None)
        with steer_lock:
            # Prevent a poll callback waiting behind an in-flight write from
            # submitting after the handoff snapshot is taken.
            torn_down = True

        if cancelled:
            if owns_client:
                from agent.chat_target import close_owned_client
                close_owned_client(client)
            return {
                "offset": current_offset, "last_message_id": converter.last_message_id,
                "session_id": session_id, "is_done": False, "result_data": None,
                "status": "monitoring", "delivery_states": ledger.states,
                "input_groups": ledger.groups, "lifecycle_observed": ledger.lifecycle_observed,
                "pending_result": result_data, "pending_context_usage": context_usage,
                "has_usable_output": converter.has_usable_output,
            }

        # Resolve the no-result outcome while the client is still open: the
        # self-kill sentinel check, tmux liveness check, and exit-code read
        # all need SSH.
        no_result_session_alive = False
        no_result_error = None
        resume_refused = False
        self_killed = False
        if exit_reason is None and result_data is None:
            self_killed = _consume_self_kill_sentinel(client, chat_id)
            if not self_killed:
                no_result_session_alive = _tmux_session_alive(client, chat_id, node=node)
                if not no_result_session_alive:
                    resume_refused = _resume_refused(client, chat_id)
                    no_result_error = _no_result_error_message(
                        client, chat_id, "Claude Code", stream_error,
                        resume_refused=resume_refused, node=node,
                    )

        if (exit_reason is None and result_data is not None and ledger.outstanding()
                and _tmux_session_alive(client, chat_id, node=node)):
            if owns_client:
                from agent.chat_target import close_owned_client
                close_owned_client(client)
            return {
                "offset": current_offset, "last_message_id": converter.last_message_id,
                "session_id": session_id, "is_done": False, "result_data": None,
                "status": "monitoring", "delivery_states": ledger.states,
                "input_groups": ledger.groups, "lifecycle_observed": ledger.lifecycle_observed,
                "pending_result": result_data, "pending_context_usage": context_usage,
                "has_usable_output": converter.has_usable_output,
            }

        if owns_client:
            from agent.chat_target import close_owned_client
            close_owned_client(client)

        if exit_reason == "interrupted" and not interrupt_kill_verified:
            # The kill did not confirm `cc-<id>` is gone. Release this tail so
            # the monitor re-tails and the next pass retries the kill.
            return {
                "offset": current_offset,
                "last_message_id": converter.last_message_id,
                "session_id": session_id,
                "is_done": False,
                "result_data": None,
                "status": "monitoring",
                "delivery_states": ledger.states,
                "input_groups": ledger.groups,
                "lifecycle_observed": ledger.lifecycle_observed,
                "pending_result": result_data,
                "pending_context_usage": context_usage,
                "has_usable_output": converter.has_usable_output,
            }

        if exit_reason == "interrupted":
            return {
                "offset": current_offset,
                "last_message_id": converter.last_message_id,
                "session_id": session_id,
                "is_done": True,
                "result_data": None,
                "status": "interrupted",
                "delivery_states": ledger.states,
                "input_groups": ledger.groups,
                "lifecycle_observed": ledger.lifecycle_observed,
                "pending_result": result_data,
                "pending_context_usage": context_usage,
                "has_usable_output": converter.has_usable_output,
            }

        if exit_reason == "deadline":
            return {
                "offset": current_offset,
                "last_message_id": converter.last_message_id,
                "session_id": session_id,
                "is_done": False,
                "result_data": None,
                "status": "monitoring",
                "delivery_states": ledger.states,
                "input_groups": ledger.groups,
                "lifecycle_observed": ledger.lifecycle_observed,
                "pending_result": result_data,
                "pending_context_usage": context_usage,
                "has_usable_output": converter.has_usable_output,
            }

        # Process finished normally
        status = "completed"
        if result_data is None:
            if self_killed:
                # We tore this session down ourselves (steer/interrupt) —
                # not an external crash. Resume monitoring instead of
                # persisting the generic death report.
                logger.warning(
                    "tail_ssh_output: chat_id={} no result event but session was self-killed (offset={}); suppressing death report",
                    chat_id, current_offset,
                )
                return {
                    "offset": current_offset,
                    "last_message_id": converter.last_message_id,
                    "session_id": session_id,
                    "is_done": False,
                    "result_data": None,
                    "status": "monitoring",
                    "delivery_states": ledger.states,
                    "input_groups": ledger.groups,
                    "lifecycle_observed": ledger.lifecycle_observed,
                    "pending_result": result_data,
                    "pending_context_usage": context_usage,
                    "has_usable_output": converter.has_usable_output,
                }
            if no_result_session_alive:
                # The tail stream ended without a `result` event but the tmux
                # session is still alive: the turn is still running (e.g. a
                # transient tail death at a Lambda handoff). Resume monitoring
                # instead of declaring a false death.
                logger.warning(
                    "tail_ssh_output: chat_id={} no result event but tmux session alive (offset={}); resuming monitoring",
                    chat_id, current_offset,
                )
                return {
                    "offset": current_offset,
                    "last_message_id": converter.last_message_id,
                    "session_id": session_id,
                    "is_done": False,
                    "result_data": None,
                    "status": "monitoring",
                    "delivery_states": ledger.states,
                    "input_groups": ledger.groups,
                    "lifecycle_observed": ledger.lifecycle_observed,
                    "pending_result": result_data,
                    "pending_context_usage": context_usage,
                    "has_usable_output": converter.has_usable_output,
                }
            # tmux session exited without ever emitting a stream-json `result`
            # event: a startup failure that died before the CLI could report one
            # (missing or mid-upgrade binary, node OOM) or an external
            # SIGTERM/SIGKILL (reaper/OOM). Notably NOT where a refused `-r <id>`
            # lands — the CLI reports that in an error result event, so it takes
            # the branch below. The launcher exit code was read above for a
            # precise message so the chat doesn't silently die.
            logger.warning(
                "tail_ssh_output: chat_id={} exited with no result event (offset={})",
                chat_id, current_offset,
            )
            status = "error"
            result_data = {
                "is_error": True,
                "result": no_result_error,
            }
        elif result_data.get("is_error"):
            status = "error"
            # The branch a real refusal takes: an error *result* event, not the
            # absence of one. Its `errors` list carries the CLI's own refusal
            # message while `result` is absent, so without this the turn is
            # reported as a bare "exited with an error" and the dead handle is
            # written straight back (the refusal event echoes the refused id as
            # its `session_id`), wedging the chat forever.
            if _result_event_resume_refused(result_data):
                resume_refused = True
                if not result_data.get("result"):
                    result_data = {
                        **result_data,
                        "result": _resume_refused_message(
                            "Claude Code", _stream_error_suffix(stream_error)
                        ),
                    }

        return {
            "offset": current_offset,
            "last_message_id": converter.last_message_id,
            "session_id": result_data.get("session_id") or session_id if result_data else session_id,
            "is_done": True,
            "result_data": result_data,
            "status": status,
            "delivery_states": ledger.states,
            "input_groups": ledger.groups,
            "lifecycle_observed": ledger.lifecycle_observed,
            "has_usable_output": converter.has_usable_output,
            "context_usage": context_usage,
            # True only where Claude Code itself named the session id as the
            # cause — in the error result event's `errors` list, or in this run's
            # stderr on the no-result branch. The worker drops the handle on this
            # and on nothing else.
            "resume_refused": resume_refused,
        }

    except Exception as e:
        logger.error("tail_ssh_output error: {} {}", type(e).__name__, e)
        if owns_client:
            from agent.chat_target import close_owned_client
            close_owned_client(client)
        return {
            "offset": current_offset,
            "last_message_id": converter.last_message_id if converter else last_message_id,
            "session_id": session_id,
            "is_done": False,
            "result_data": None,
            "status": "error",
            "delivery_states": ledger.states,
            "input_groups": ledger.groups,
            "lifecycle_observed": ledger.lifecycle_observed,
            "has_usable_output": converter.has_usable_output,
            "pending_context_usage": context_usage,
        }
