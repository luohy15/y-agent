"""Convert DeepSeek Harness (dsh) `--json` events to y-agent Message DTOs,
and provide SSH helpers for detached tmux-based execution.

`dsh --profile headless --json -` emits one NDJSON object per line:

  - session     : sessionId, once, before the task is submitted
  - status      : turn_start / step_start / step_end (usage on step_end)
  - thinking    : one committed assistant reasoning block, buffered into the
                  next committed message (todo 4616)
  - text        : one committed assistant answer block
  - tool_call   : callId, tool, input
  - tool_result : callId, status, result
  - final       : terminal turn reason and text
  - error       : failure before a terminal turn
  - result      : the shared launcher's own refusal record (`is_error`), e.g. a
                  missing work dir or the disk-floor check

Exit code is 0 only for a completed final turn. A mid-run message is delivered
live through the `y-agent-steer` plugin staged beside the launch patch: the
running turn consumes it at its next step boundary. When that plugin has not
confirmed a live agent, the message ends the turn instead and closeout
relaunches the same session with `--session-id`.
"""

import asyncio
import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Callable, Dict, List, Optional, Tuple

if TYPE_CHECKING:
    from agent.detach import DetachBackendSpec

from loguru import logger

from storage.entity.dto import Message
from storage.util import generate_message_id, get_utc_iso8601_timestamp, get_unix_timestamp
from agent import dsh_bearer, dsh_openrouter, dsh_overrides, dsh_prompt, dsh_replay, dsh_session_affinity, dsh_steer
from agent.claude_code import (
    parse_stream_line,
    _shell_quote,
    _ssh_exec,
    _no_result_error_message,
    _tmux_session_alive,
    _kill_session_marking_self_killed,
    _consume_self_kill_sentinel,
    _pkill_tail_cmd,
    _build_tail_cmd,
)
from agent.input_ledger import InputLedger, SUBMITTED, native_input_uuid

# Headless dsh builds exactly one `{type:"text"}` user message, so an attached
# image reaches the model through its own `read_image` tool rather than a native
# content block (todo 4590). This block is host-owned: it names every staged
# path and is never reworded by a module bundle.
ATTACHED_IMAGES_HEADER = "Attached images for this turn are staged on the node:"
ATTACHED_IMAGES_FOOTER = (
    "Call the `read_image` tool on each path above before answering, and answer "
    "from what the image shows."
)
# `--json` bounds every string and key of a projected event to 8 KiB and the
# whole line to 32 KiB, flagging the event with `truncated: true`; only the
# terminal `final` is exempt. A tool payload over the cap reaches us cut, so
# the result carries this marker instead of silently looking complete.
TRUNCATION_SUFFIX = "[dsh output truncated: 8 KiB json cap]"

PATCH_SUFFIX = ".dsh-patch.yml"
STDIN_SUFFIX = ".stdin"
TMUX_SHIM_DIR_SUFFIX = ".dsh-bin"
MAX_COUNTER = 2_147_483_647

# Staged as `/tmp/cc-<chat_id>.dsh-bin/tmux` and put first on PATH for the dsh
# process (todo 5166). The dsh bash tool runs each call in a transient systemd
# scope that is SIGTERMed when the turn ends, so tmux servers cannot live there.
# Harness `cc-*` sessions stay on the `y-agent` socket; data-plane long-running
# jobs use `y-agent-work`, whose server the shim starts under the transient user
# unit `y-agent-tmux-data` (with `exit-empty off`) so it outlives the turn. A
# bare `tmux` call routes to `y-agent-work`, an explicit `-L y-agent-work` also
# bootstraps the server before passing through, and explicit `-L y-agent` or
# other `-L`/`-S` pass through unchanged. `kill-server` on `y-agent` is refused,
# as is a bare `kill-server` (it would kill the data server); nodes without
# systemd (mac) skip the keepalive and pass through directly.
TMUX_SHIM_SCRIPT = """#!/bin/sh
# y-agent dsh tmux shim (todo 5166). Staged per chat and prepended to PATH.
real=""
old_ifs=$IFS
IFS=:
for dir in $PATH; do
  [ -n "$dir" ] || dir=.
  candidate="$dir/tmux"
  if [ -x "$candidate" ] && [ ! -d "$candidate" ] && [ ! "$candidate" -ef "$0" ]; then
    real="$candidate"
    break
  fi
done
IFS=$old_ifs
if [ -z "$real" ]; then
  echo "tmux shim: real tmux not found in PATH" >&2
  exit 127
fi

has_socket=0
socket_kind=""
socket_val=""
cmd=""
prev=""
arg_pos=0
cmd_pos=-1
for arg in "$@"; do
  if [ -n "$prev" ]; then
    if [ "$prev" = "-L" ]; then
      has_socket=1
      socket_kind="-L"
      socket_val="$arg"
    elif [ "$prev" = "-S" ]; then
      has_socket=1
      socket_kind="-S"
      socket_val="$arg"
    fi
    prev=""
    arg_pos=$((arg_pos + 1))
    continue
  fi
  if [ -n "$cmd" ]; then
    break
  fi
  case "$arg" in
    -L) prev="-L" ;;
    -S) prev="-S" ;;
    -f|-T) prev="-skip" ;;
    -L?*) has_socket=1; socket_kind="-L"; socket_val="${arg#-L}" ;;
    -S?*) has_socket=1; socket_kind="-S"; socket_val="${arg#-S}" ;;
    -*) ;;
    *) cmd="$arg"; cmd_pos="$arg_pos" ;;
  esac
  arg_pos=$((arg_pos + 1))
done

if [ "$cmd" = "kill-server" ]; then
  if [ "$has_socket" = 0 ]; then
    echo "tmux shim: refusing bare kill-server: it would kill the y-agent-work data server; use 'tmux -L y-agent-work kill-session -t <session>' or explicit 'tmux -L y-agent-work kill-server'" >&2
    exit 1
  fi
  if [ "$socket_kind" = "-L" ] && [ "$socket_val" = "y-agent" ]; then
    echo "tmux shim: refusing kill-server on the y-agent harness socket; use 'tmux -L y-agent kill-session -t <session>' instead" >&2
    exit 1
  fi
  exec "$real" "$@"
fi

quote_arg() {
  _qval=$1
  _qout="'"
  while :; do
    case "$_qval" in
      *"'"*)
        _qout="${_qout}${_qval%%\\'*}'\\''"
        _qval=${_qval#*\\'}
        ;;
      *)
        _qout="${_qout}${_qval}'"
        break
        ;;
    esac
  done
  quoted=$_qout
}

# Inject the caller's whitelist context into new-session panes (todo 5198).
if [ "$cmd" = "new-session" ]; then
  rebuilt=""
  arg_pos=0
  for arg in "$@"; do
    quote_arg "$arg"
    rebuilt="$rebuilt $quoted"
    if [ "$arg_pos" = "$cmd_pos" ]; then
      for key in Y_CHAT_ID Y_TRACE_ID Y_ROLE Y_FROM_CHAT Y_AGENT_HOME Y_AGENT_WORKSPACE Y_AGENT_LANGUAGE Y_AGENT_TIMEZONE Y_USER_ID; do
        eval "val=\\${$key-}"
        if [ -n "$val" ]; then
          quote_arg "-e"
          rebuilt="$rebuilt $quoted"
          quote_arg "$key=$val"
          rebuilt="$rebuilt $quoted"
        fi
      done
    fi
    arg_pos=$((arg_pos + 1))
  done
  eval "set -- $rebuilt"
fi

use_work=0
if [ "$has_socket" = 0 ]; then
  use_work=1
elif [ "$socket_kind" = "-L" ] && [ "$socket_val" = "y-agent-work" ]; then
  use_work=1
fi

if [ "$use_work" = 1 ]; then
  if ! "$real" -L y-agent-work list-sessions >/dev/null 2>&1; then
    if ! command -v systemd-run >/dev/null 2>&1; then
      if [ "$has_socket" = 0 ]; then
        exec "$real" -L y-agent-work "$@"
      fi
      exec "$real" "$@"
    fi
    shim_dir=${0%/*}
    [ "$shim_dir" != "$0" ] || shim_dir=.
    data_conf="$shim_dir/tmux-data.conf"
    systemctl --user reset-failed y-agent-tmux-data.service >/dev/null 2>&1 || true
    if ! systemd-run --user --unit=y-agent-tmux-data --service-type=forking \
        "$real" -L y-agent-work -f "$data_conf" start-server >/dev/null; then
      echo "tmux shim: failed to start the y-agent-work tmux server under systemd-run (unit y-agent-tmux-data)" >&2
      exit 1
    fi
  fi
  if [ "$has_socket" = 0 ]; then
    exec "$real" -L y-agent-work "$@"
  fi
  exec "$real" "$@"
fi
exec "$real" "$@"
"""

# Versioned dsh installs on the execution node (todo 4974). A pinned chat
# resolves its binary here and never falls back to PATH.
DSH_VERSIONS_DIR_DEFAULT = "/Users/roy/luohy15/agent/dsh-versions"
_DSH_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+-]*$")


def dsh_versions_dir(env: Optional[Dict[str, str]] = None) -> str:
    """The node's dsh version store root (env override, else the default)."""
    source = os.environ if env is None else env
    value = (source.get("DSH_VERSIONS_DIR") or "").strip()
    return value or DSH_VERSIONS_DIR_DEFAULT


def validate_dsh_version(version) -> str:
    """Validate one dsh version token; it names a directory and an argv[0]."""
    if not isinstance(version, str) or not version:
        raise ValueError("dsh version must be a nonempty string")
    if ".." in version or not _DSH_VERSION_RE.fullmatch(version):
        raise ValueError(f"invalid dsh version: {version!r}")
    return version


def dsh_version_binary(version: str, versions_dir: Optional[str] = None) -> str:
    """Absolute path of one pinned dsh version's binary on the node."""
    validate_dsh_version(version)
    root = versions_dir or dsh_versions_dir()
    return os.path.join(root, version, "node_modules", ".bin", "dsh")


def probe_dsh_version(client, binary: str, expected: str) -> str:
    """Run `<binary> --version` on the node and require an exact match."""
    validate_dsh_version(expected)
    try:
        output = _ssh_exec(client, f"{_shell_quote(binary)} --version").strip()
    except Exception as exc:
        raise RuntimeError(
            f"dsh {expected} is unavailable at {binary}: {exc}"
        ) from exc
    if output != expected:
        raise RuntimeError(
            f"dsh version mismatch at {binary}: requested {expected}, node reported {output!r}"
        )
    return output


def patch_path(chat_id: str) -> str:
    return f"/tmp/cc-{chat_id}{PATCH_SUFFIX}"


def tmux_shim_dir(chat_id: str) -> str:
    return f"/tmp/cc-{chat_id}{TMUX_SHIM_DIR_SUFFIX}"


def tmux_shim_path(chat_id: str) -> str:
    return f"{tmux_shim_dir(chat_id)}/tmux"


TMUX_DATA_CONF_NAME = "tmux-data.conf"
TMUX_DATA_CONF_SCRIPT = "set-option -g exit-empty off\n"


def tmux_data_conf_path(chat_id: str) -> str:
    return f"{tmux_shim_dir(chat_id)}/{TMUX_DATA_CONF_NAME}"


def _dsh_install_tmux_shim(client, chat_id: str) -> None:
    """Stage the executable tmux shim and its persistent-server conf."""
    directory = tmux_shim_dir(chat_id)
    _ssh_exec(client, f"mkdir -p {_shell_quote(directory)}")
    sftp = client.open_sftp()
    try:
        with sftp.open(tmux_shim_path(chat_id), "wb") as f:
            f.write(TMUX_SHIM_SCRIPT.encode("utf-8"))
        sftp.chmod(tmux_shim_path(chat_id), 0o755)
        with sftp.open(tmux_data_conf_path(chat_id), "wb") as f:
            f.write(TMUX_DATA_CONF_SCRIPT.encode("utf-8"))
    finally:
        sftp.close()


def stdin_path(chat_id: str) -> str:
    return f"/tmp/cc-{chat_id}{STDIN_SUFFIX}"


def normalize_usage(usage) -> dict:
    """Map one dsh step's usage counters into the shared schema.

    dsh reports cache-exclusive `inputTokens` and disjoint cache counters, so
    the mapping is direct. Missing or malformed counters stay unknown.
    """
    usage = usage if isinstance(usage, dict) else {}

    def counter(name):
        value = usage.get(name)
        return value if type(value) is int and 0 <= value <= MAX_COUNTER else None

    result = {
        "input_tokens": counter("inputTokens"),
        "output_tokens": counter("outputTokens"),
        "cache_read_tokens": counter("cacheReadTokens"),
        "cache_creation_tokens": counter("cacheWriteTokens"),
    }
    result["usage_state"] = "observed" if any(value is not None for value in result.values()) else "missing"
    return result


def sum_step_usage(step_usages) -> dict:
    """Sum normalized step counters across one turn.

    A counter is NULL only when no step reported it; otherwise the observed
    values are summed and a step with unknown usage contributes nothing.
    """
    counters = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens")
    totals = {name: None for name in counters}
    for step in step_usages or ():
        usage = step.get("usage") if isinstance(step, dict) else None
        if not isinstance(usage, dict):
            continue
        for name in counters:
            value = usage.get(name)
            if type(value) is not int or value < 0:
                continue
            totals[name] = value if totals[name] is None else totals[name] + value
    totals["usage_state"] = "observed" if any(value is not None for value in totals.values()) else "missing"
    return totals


def _iso_from_epoch(value) -> Optional[str]:
    if not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(value, tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _reason_text(reason) -> Tuple[bool, str]:
    """`(completed, error_text)` for one final turn reason."""
    kind = reason.get("kind") if isinstance(reason, dict) else reason
    if kind == "completed":
        return True, ""
    error = reason.get("error") if isinstance(reason, dict) else None
    if isinstance(error, dict):
        message = error.get("message")
        code = error.get("code")
        if isinstance(message, str) and message:
            return False, message
        if isinstance(code, str) and code:
            return False, code
    if isinstance(error, str) and error:
        return False, error
    return False, f"dsh turn ended: {kind if kind else 'unknown'}"


def _reason_error_fields(reason) -> Dict[str, object]:
    """The provider error code and status carried by a final turn reason.

    `_reason_text` keeps only the human message for display, which drops the
    provider's structured fault fields. Provider failover needs them when the
    message is empty or does not name the fault (todo 4890).
    """
    if not isinstance(reason, dict):
        return {}
    error = reason.get("error")
    if not isinstance(error, dict):
        return {}
    fields: Dict[str, object] = {}
    code = error.get("code")
    if isinstance(code, str) and code:
        fields["error_code"] = code
    status = error.get("status")
    if isinstance(status, (int, str)) and status != "":
        fields["error_status"] = status
    return fields


def _tool_error_text(error) -> str:
    if isinstance(error, dict):
        message = error.get("message")
        if isinstance(message, str) and message:
            return message
        code = error.get("code")
        if isinstance(code, str) and code:
            return code
    if isinstance(error, str) and error:
        return error
    return "tool error"


class DshStreamConverter:
    """Stateful NDJSON converter. Every committed block is one message.

    Assistant text is held after the last tool boundary instead of emitted at
    once: a bounded `text` event may be cut at 8 KiB, while the terminal
    `final.text` is the lossless answer. A `tool_call` / `tool_result` /
    `thinking` / `error` event flushes the held text (it is the answer so far,
    and the next event starts a new block), and `final` replaces the held batch
    with its own text when it carries one.
    """

    def __init__(self, last_message_id: Optional[str] = None):
        self.last_message_id = last_message_id
        self.session_id: Optional[str] = None
        self.model: Optional[str] = None
        self.has_usable_output: bool = False
        self.final_data: Optional[Dict] = None
        self.error_data: Optional[Dict] = None
        self.step_usages: List[Dict] = []
        # The last step that reported usage. Headless dsh sums a step's committed
        # assistant message with any retried attempts, so this is one step's
        # spend, an approximation of the prompt occupancy closeout badges with;
        # dsh's exact meter (`dsh-token-meter`) is not in the headless JSON.
        # `observed_at` is the `step_end` clock the resume gate ages this
        # evidence by (todo 4618), never the turn start.
        self.request_usage: Optional[Dict] = None
        # Per-step timing (todo 5102): `started_at` is `step_start`, and
        # `model_ended_at` is the first committed assistant event
        # (`thinking` / `text` / `tool_call`) of that step. The ledger's
        # `duration_ms` is the model phase only; the full step wall clock rides
        # beside it for provider attribution.
        self._step_timers: Dict[object, Dict[str, Optional[float]]] = {}
        self._active_step: Optional[object] = None
        self._tool_calls: Dict[str, Dict] = {}
        self._saw_assistant_text = False
        # Thinking blocks arrive as their own events, ahead of the answer or a
        # tool call they explain. They are buffered and attached to the next
        # committed message, so a thinking block never becomes an empty
        # assistant bubble on its own (todo 4616).
        self._pending_reasoning: List[str] = []
        # Assistant text since the last tool boundary, not yet committed.
        self._pending_text: List[str] = []

    def _emit(self, msg: Message) -> Message:
        msg.parent_id = self.last_message_id
        self.last_message_id = msg.id
        self.has_usable_output = True
        return msg

    def _take_reasoning(self) -> Optional[str]:
        """The buffered thinking so far, consumed by the next message."""
        if not self._pending_reasoning:
            return None
        reasoning = "".join(self._pending_reasoning)
        self._pending_reasoning = []
        return reasoning

    def _flush_text(self) -> List[Message]:
        """Commit the held assistant text as one message, if any is held."""
        if not self._pending_text:
            return []
        content = "".join(self._pending_text)
        self._pending_text = []
        self._saw_assistant_text = True
        return [self._emit(self._assistant(content, reasoning=self._take_reasoning()))]

    def _assistant(self, content: str, tool_calls=None, reasoning: Optional[str] = None) -> Message:
        payload = {
            "role": "assistant",
            "content": content,
            "timestamp": get_utc_iso8601_timestamp(),
            "unix_timestamp": get_unix_timestamp(),
            "id": generate_message_id(),
            "provider": "dsh",
        }
        if self.model:
            payload["model"] = self.model
        if reasoning is not None:
            payload["reasoning_content"] = reasoning
        if tool_calls:
            payload["tool_calls"] = tool_calls
        return Message.from_dict(payload)

    def _mark_model_committed(self) -> None:
        """Stamp the active step's first committed assistant event.

        The step's model phase ends at the first `thinking` / `text` /
        `tool_call` projection of its committed assistant message; the rest of
        the step is tool execution and is excluded from Speed (todo 5102).
        """
        key = self._active_step
        if key is None:
            return
        timer = self._step_timers.get(key)
        if timer is not None and timer.get("model_ended_at") is None:
            timer["model_ended_at"] = time.time()

    def _status(self, obj: Dict) -> List[Message]:
        phase = obj.get("phase")
        key = (obj.get("turn"), obj.get("step"))
        if phase == "step_start":
            self._step_timers[key] = {"started_at": time.time(), "model_ended_at": None}
            self._active_step = key
            return []
        if phase != "step_end":
            return []
        timer = self._step_timers.pop(key, None)
        if self._active_step == key:
            self._active_step = None
        ended = time.time()
        started = timer.get("started_at") if timer else None
        model_ended = timer.get("model_ended_at") if timer else None
        usage = normalize_usage(obj.get("usage"))
        self.step_usages.append({
            "turn": obj.get("turn"),
            "step": obj.get("step"),
            "occurred_at": _iso_from_epoch(started),
            "duration_ms": (
                int((model_ended - started) * 1000)
                if started is not None and model_ended is not None
                else None
            ),
            "wall_duration_ms": (
                int((ended - started) * 1000) if started is not None else None
            ),
            "usage": usage,
        })
        if usage.get("usage_state") == "observed":
            # The evidence's clock is this `step_end`; a resumed segment keeps
            # it in the pending state, and closeout ages it from here.
            self.request_usage = dict(usage, observed_at=get_utc_iso8601_timestamp())
        return []

    def _tool_call(self, obj: Dict) -> List[Message]:
        messages = self._flush_text()
        call_id = obj.get("callId") or generate_message_id()
        tool = obj.get("tool") or "tool"
        if obj.get("truncated"):
            # The call itself still runs; only the arguments we persist are cut.
            logger.warning("dsh tool call args truncated: tool={} call_id={}", tool, call_id)
        raw_input = obj.get("input")
        if isinstance(raw_input, str):
            try:
                arguments = json.loads(raw_input)
            except ValueError:
                arguments = {"input": raw_input}
        elif raw_input is None:
            arguments = {}
        else:
            arguments = raw_input
        self._tool_calls[call_id] = {"name": tool, "arguments": arguments}
        messages.append(self._emit(self._assistant("", [{
            "id": call_id,
            "type": "function",
            "function": {"name": tool, "arguments": json.dumps(arguments)},
            "status": "approved",
        }], reasoning=self._take_reasoning())))
        return messages

    def _tool_result(self, obj: Dict) -> List[Message]:
        messages = self._flush_text()
        call_id = obj.get("callId")
        info = self._tool_calls.pop(call_id, {"name": "tool", "arguments": {}}) if call_id else {
            "name": "tool", "arguments": {}}
        result = obj.get("result")
        if isinstance(result, str):
            content = result
        elif result is None:
            content = ""
        else:
            content = json.dumps(result)
        if obj.get("status") == "error":
            suffix = f"[dsh tool error] {_tool_error_text(obj.get('error'))}"
            content = f"{content.rstrip()}\n{suffix}" if content else suffix
        if obj.get("truncated"):
            # Last, so the marker is the suffix a reader checks for even when the
            # cutoff already looks like a complete answer.
            content = f"{content.rstrip()}\n{TRUNCATION_SUFFIX}" if content else TRUNCATION_SUFFIX
        messages.append(self._emit(Message.from_dict({
            "role": "tool",
            "content": content,
            "timestamp": get_utc_iso8601_timestamp(),
            "unix_timestamp": get_unix_timestamp(),
            "id": generate_message_id(),
            "tool": info.get("name"),
            "arguments": info.get("arguments"),
            "tool_call_id": call_id,
        })))
        return messages

    def _final(self, obj: Dict) -> List[Message]:
        sid = obj.get("sessionId")
        if isinstance(sid, str) and sid:
            self.session_id = sid
        completed, error_text = _reason_text(obj.get("reason"))
        text = obj.get("text")
        messages: List[Message] = []
        if completed:
            self.final_data = {"is_error": False, "result": text if isinstance(text, str) else ""}
        else:
            self.error_data = {
                "is_error": True,
                "result": error_text,
                **_reason_error_fields(obj.get("reason")),
            }
        # `final` is the only lossless event in the stream; the bounded `text`
        # blocks that followed the last tool boundary are replaced by it rather
        # than emitted twice. Without a terminal text, the held batch is all this
        # turn has (a non-completed final may still carry a partial answer).
        if isinstance(text, str) and text:
            if self._pending_text or not self._saw_assistant_text:
                self._pending_text = []
                self._saw_assistant_text = True
                messages.append(self._emit(self._assistant(text, reasoning=self._take_reasoning())))
        else:
            messages.extend(self._flush_text())
        return messages

    def process_line(self, line: str) -> List[Message]:
        obj = parse_stream_line(line)
        if not isinstance(obj, dict):
            return []
        event = obj.get("type")
        if event == "session":
            sid = obj.get("sessionId")
            if isinstance(sid, str) and sid:
                self.session_id = sid
            return []
        if event == "status":
            return self._status(obj)
        if event in ("thinking", "text", "tool_call"):
            self._mark_model_committed()
        if event == "thinking":
            # A new thinking block closes the answer text it follows.
            messages = self._flush_text()
            text = obj.get("text")
            if isinstance(text, str) and text:
                self._pending_reasoning.append(text)
            return messages
        if event == "text":
            text = obj.get("text")
            if isinstance(text, str) and text:
                self._pending_text.append(text)
            return []
        if event == "tool_call":
            return self._tool_call(obj)
        if event == "tool_result":
            return self._tool_result(obj)
        if event == "final":
            return self._final(obj)
        if event == "result" and obj.get("is_error"):
            messages = self._flush_text()
            # The shared detached launcher writes its own refusal record into
            # the same stdout file (missing work dir, disk floor). dsh itself
            # only emits `final` / `error`, so surface this rather than fall
            # through to the generic exit-code diagnostic.
            result = obj.get("result")
            self.error_data = {
                "is_error": True,
                "result": result if isinstance(result, str) and result else "dsh launch failed",
            }
            return messages
        if event == "error":
            messages = self._flush_text()
            message = obj.get("message")
            self.error_data = {
                "is_error": True,
                "result": message if isinstance(message, str) and message else "dsh failed",
            }
            return messages
        return []


def _dsh_pending_state(converter: DshStreamConverter) -> dict:
    """Tentative end state persisted across a Lambda handoff.

    Accumulated step usage, final-request occupancy and any terminal result
    ride along so a later segment neither loses the earlier steps nor reports a
    completed turn as still running. In-flight step timing rides along too, so
    a handoff between `step_start` and `step_end` keeps the model phase
    measured from the original start. Held text and its reasoning ride along
    too: they were not emitted by this segment, so dropping them would lose
    the answer (or attach it to the wrong block) after the handoff.
    """
    return {
        "type": "dsh_pending",
        "session_id": converter.session_id,
        "model": converter.model,
        "step_usages": list(converter.step_usages),
        "step_timers": [
            {
                "key": list(key),
                "started_at": timer.get("started_at"),
                "model_ended_at": timer.get("model_ended_at"),
            }
            for key, timer in converter._step_timers.items()
        ],
        "active_step": list(converter._active_step) if converter._active_step is not None else None,
        "request_usage": converter.request_usage,
        "pending_text": list(converter._pending_text),
        "pending_reasoning": list(converter._pending_reasoning),
        "has_usable_output": converter.has_usable_output,
        "result_data": converter.final_data or converter.error_data,
    }


def _restore_dsh_pending(converter: DshStreamConverter, data) -> Optional[dict]:
    """Restore a carried pending state. Returns its terminal result, if any."""
    if not isinstance(data, dict) or data.get("type") != "dsh_pending":
        return None
    if isinstance(data.get("session_id"), str) and data["session_id"]:
        converter.session_id = data["session_id"]
    if isinstance(data.get("model"), str) and data["model"]:
        converter.model = data["model"]
    carried_steps = data.get("step_usages")
    if isinstance(carried_steps, list):
        converter.step_usages = [step for step in carried_steps if isinstance(step, dict)]
    carried_usage = data.get("request_usage")
    if isinstance(carried_usage, dict):
        converter.request_usage = carried_usage
    carried_timers = data.get("step_timers")
    if isinstance(carried_timers, list):
        timers: Dict[object, Dict[str, Optional[float]]] = {}
        for item in carried_timers:
            if not isinstance(item, dict):
                continue
            key = item.get("key")
            if isinstance(key, list) and len(key) == 2:
                key = tuple(key)
            if not isinstance(key, tuple):
                continue
            timers[key] = {
                "started_at": item.get("started_at"),
                "model_ended_at": item.get("model_ended_at"),
            }
        converter._step_timers = timers
    carried_active = data.get("active_step")
    if isinstance(carried_active, list) and len(carried_active) == 2:
        carried_active = tuple(carried_active)
    if isinstance(carried_active, tuple) and carried_active in converter._step_timers:
        converter._active_step = carried_active
    carried_text = data.get("pending_text")
    if isinstance(carried_text, list):
        converter._pending_text = [item for item in carried_text if isinstance(item, str)]
    carried_reasoning = data.get("pending_reasoning")
    if isinstance(carried_reasoning, list):
        converter._pending_reasoning = [item for item in carried_reasoning if isinstance(item, str)]
    converter.has_usable_output = bool(data.get("has_usable_output")) or converter.has_usable_output
    carried_terminal = data.get("result_data")
    return carried_terminal if isinstance(carried_terminal, dict) else None


def build_dsh_argv(patch_path: Optional[str] = None, session_id: Optional[str] = None,
                   binary: Optional[str] = None) -> List[str]:
    """Launcher flags precede app flags; the task text arrives on stdin via `-`."""
    cmd = [binary or "dsh", "--profile", "headless"]
    if patch_path:
        cmd.extend(["--patch", patch_path])
    cmd.append("--json")
    if session_id:
        cmd.extend(["--session-id", session_id])
    cmd.append("-")
    return cmd


def attached_images_block(images: List[str]) -> str:
    """The host-owned prompt block naming this turn's staged image paths."""
    lines = [ATTACHED_IMAGES_HEADER, *(f"- {path}" for path in images), "", ATTACHED_IMAGES_FOOTER]
    return "\n".join(lines)


def _dsh_stdin_text(prompt: str, images: Optional[List[str]] = None) -> str:
    """The task text dsh reads from stdin, with staged images named in it."""
    return prompt if not images else f"{prompt}\n\n{attached_images_block(list(images))}"


def _dsh_write_stdin(client, chat_id: str, prompt: str,
                     images: Optional[List[str]] = None) -> None:
    """Write the task text to /tmp/cc-<chat_id>.stdin via SFTP.

    The prompt can exceed the tmux command limit, so it never enters the tmux
    command; the exec string only redirects this file into `dsh -`.
    """
    payload = _dsh_stdin_text(prompt, images).encode("utf-8")
    sftp = client.open_sftp()
    try:
        with sftp.open(stdin_path(chat_id), "wb") as f:
            f.write(payload)
    finally:
        sftp.close()


def _dsh_build_exec(cmd: List[str], chat_id: str, prompt: str, images: Optional[List[str]] = None) -> str:
    """`PATH=<shim dir>:$PATH dsh ... - < /tmp/cc-<chat_id>.stdin`.

    The task text and shim are staged in setup; the PATH prefix makes dsh's
    bash tool resolve the tmux shim (todo 5166).
    """
    argv = list(cmd) or ["dsh", "--profile", "headless", "--json", "-"]
    quoted = " ".join(_shell_quote(part) for part in argv)
    shim = _shell_quote(tmux_shim_dir(chat_id))
    return f"PATH={shim}:$PATH {quoted} < {_shell_quote(stdin_path(chat_id))}"


def _dsh_parse_initial(obj: Dict) -> Optional[str]:
    if isinstance(obj, dict) and obj.get("type") == "session":
        sid = obj.get("sessionId")
        return sid if isinstance(sid, str) and sid else None
    return None


def _stage_overrides(client, chat_id: str, bundle: dsh_overrides.DshOverrides,
                     openrouter: bool = False, pipe: Optional[str] = None) -> None:
    """Stage the plugin bytes of every plugin the launch patch inserts.

    The patch is written first, and only the plugins it names are staged: the
    usage normalizer rides the OpenRouter route alone, and the steer installer
    is what resets and creates the spool directory its own config points at.
    The replay repair is host-owned and always inserted, so it is staged on
    every launch. Every wired plugin file is rewritten on each launch, so a
    file left from an earlier launch can never be loaded in place of a plugin
    this launch does not insert.
    """
    resolved_pipe = pipe or ("openrouter" if openrouter else "deepseek")
    selected = {plugin.id: plugin for plugin in bundle.plugins}
    installers = {
        "dsh-replay-repair": dsh_replay.install,
        "dsh-session-affinity": dsh_session_affinity.install,
        "dsh-bearer-auth": dsh_bearer.install,
        "y-agent-steer": dsh_steer.install,
        "y-agent-prompt": dsh_prompt.install,
        "dsh-openrouter-usage": dsh_openrouter.install,
    }
    for role_id, install_fn in installers.items():
        plugin = selected.get(role_id)
        inserted = not (
            role_id in dsh_overrides.ROUTE_GATED_ROLES and resolved_pipe != "openrouter"
        )
        source = (plugin.source or "").encode("utf-8") if plugin is not None and inserted else b""
        install_fn(client, chat_id, source)


def _dsh_spec(model: Optional[str] = None, effort: Optional[str] = None,
              openrouter: bool = False,
              bundle: Optional[dsh_overrides.DshOverrides] = None,
              image_input: bool = False,
              context_window: Optional[int] = None,
              started_at: Optional[int] = None,
              kernel_version_root: Optional[str] = None,
              pipe: Optional[str] = None,
              backend_version: Optional[str] = None,
              backend_binary: Optional[str] = None) -> "DetachBackendSpec":
    from agent.detach import DetachBackendSpec

    resolved_pipe = pipe or ("openrouter" if openrouter else "deepseek")

    def setup(client, chat_id, prompt, images):
        if backend_version is not None:
            probe_dsh_version(client, backend_binary, backend_version)
        selected = bundle if bundle is not None else dsh_overrides.empty_bundle()
        # The OpenRouter normalization plugin is the only resource with a host
        # copy: without a module bundle the launch is the host base patch plus
        # that one plugin. Never fail on an unavailable module (todo 4598).
        selected, used_fallback = dsh_overrides.ensure_openrouter_plugin(selected)
        if used_fallback:
            logger.warning("dsh_overrides_unavailable chat={}", chat_id)
        # The cross-model replay repair is host-owned and unconditional (todo
        # 4599): every launch, both routes and the base patch, carries it.
        selected = dsh_overrides.ensure_replay_plugin(selected)
        # Fireworks session affinity is host-owned too (todo 5131).
        selected = dsh_overrides.ensure_session_affinity_plugin(selected)
        payload = dsh_overrides.render(
            selected, model=model, effort=effort, chat_id=chat_id,
            image_input=image_input, context_window=context_window, started_at=started_at,
            pipe=resolved_pipe,
        )
        # Rendering validates and degrades a bad bundle (prose dropped, each
        # valid plugin kept), so nothing reaches the node from an unvalidated
        # bundle.
        sftp = client.open_sftp()
        try:
            with sftp.open(patch_path(chat_id), "w") as f:
                f.write(payload)
        finally:
            sftp.close()
        _dsh_write_stdin(client, chat_id, prompt, images)
        _dsh_install_tmux_shim(client, chat_id)
        _stage_overrides(client, chat_id, selected, pipe=resolved_pipe)

    return DetachBackendSpec(
        build_exec=_dsh_build_exec,
        parse_initial=_dsh_parse_initial,
        setup=setup,
        upload_images=True,
        kernel_version_root=kernel_version_root,
    )


async def start_detached_dsh_ssh(
    cmd: List[str],
    prompt: str,
    cwd: Optional[str],
    chat_id: str,
    node,
    env: Optional[Dict[str, str]] = None,
    images: Optional[List[str]] = None,
    ssh_client=None,
    unset_env: Optional[List[str]] = None,
    model: Optional[str] = None,
    effort: Optional[str] = None,
    openrouter: bool = False,
    bundle: Optional[dsh_overrides.DshOverrides] = None,
    image_input: bool = False,
    context_window: Optional[int] = None,
    started_at: Optional[int] = None,
    kernel_version_root: Optional[str] = None,
    pipe: Optional[str] = None,
    backend_version: Optional[str] = None,
    skill: Optional[str] = None,
    loaded_skill_sha: Optional[str] = None,
    resume: bool = False,
    agents_view: Optional[str] = None,
    skill_sha_out: Optional[Dict[str, str]] = None,
) -> Optional[str]:
    """Start `dsh --profile headless` in a detached tmux session on the node.

    `pipe` selects the route variant (`deepseek`, `openrouter` or `opencode`);
    the legacy `openrouter` flag is kept for callers that still pass it. The
    OpenRouter route disables thinking and inserts the usage normalizer; the
    official DeepSeek route keeps the requested effort and needs neither; the
    OpenCode route keeps the official native route rows, disables the two
    DeepSeek request-extension plugins, and does not insert the usage
    normalizer. `bundle` is the caller-loaded overrides bundle; the
    host-generated base patch plus the OpenRouter fallback applies when it is
    None. `image_input` is the resolved model's declared image capability: it
    widens the host model catalog row so `read_image` may hand the adapter an
    image (todo 4590). `context_window` and `started_at` are the dev-trace
    snapshot facts the caller resolved (todo 4677); both stay None for every
    other launch. OpenRouter provider routing and the service tier are preset
    data in the model string (todo 4762), so the launch injects neither.
    """
    from agent.detach import _start_detached_tmux
    resolved_cmd = list(cmd) if cmd else build_dsh_argv()
    backend_binary = None
    if backend_version is not None:
        backend_binary = dsh_version_binary(backend_version)
        resolved_cmd[0] = backend_binary
    return await _start_detached_tmux(
        cmd=resolved_cmd,
        prompt=prompt,
        cwd=cwd,
        chat_id=chat_id,
        node=node,
        spec=_dsh_spec(model, effort, openrouter, bundle, image_input,
                       context_window, started_at,
                       kernel_version_root=kernel_version_root, pipe=pipe,
                       backend_version=backend_version,
                       backend_binary=backend_binary),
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


async def tail_dsh_output(
    chat_id: str,
    node,
    offset: int = 0,
    last_message_id: Optional[str] = None,
    message_callback: Optional[Callable[[Message], None]] = None,
    check_interrupted_fn: Optional[Callable[[], bool]] = None,
    check_deadline_fn: Optional[Callable[[], bool]] = None,
    check_steer_fn: Optional[Callable[[], List[Tuple[str, str, list]]]] = None,
    ssh_client=None,
    input_ledger: Optional[InputLedger] = None,
    launch_input_uuid: Optional[str] = None,
    pending_result: Optional[dict] = None,
    session_id: Optional[str] = None,
    model: Optional[str] = None,
) -> dict:
    """Tail a detached dsh process's stdout file via SSH.

    A steer is delivered into the running turn when the staged plugin's `ready`
    marker exists; otherwise the turn is ended and closeout relaunches that
    session with the pending message. Only a `.consumed` marker settles a
    steered input as answered. Interrupt keeps priority. A final with a
    non-completed reason, an `error` event, a detach sentinel, or an exit with
    no terminal turn is fatal. A self-kill for steer or interrupt is not a
    death.

    `session_id` seeds the converter with the id persisted by a previous
    invocation, so a resumed tail (Lambda handoff at `offset > 0`) accepts a
    steer immediately instead of waiting for another `session` line.
    """
    from agent.poll_loop import PollLoop

    owns_client = ssh_client is None
    if owns_client:
        from agent.chat_target import open_owned_client

        ssh_client = open_owned_client(node)

    client = ssh_client
    stdout_file = f"/tmp/cc-{chat_id}.stdout"
    exit_file = f"/tmp/cc-{chat_id}.exit"

    converter = DshStreamConverter(last_message_id=last_message_id)
    if session_id:
        converter.session_id = session_id
    if model:
        converter.model = model
    ledger = input_ledger if input_ledger is not None else InputLedger(chat_id)
    result_data = pending_result if isinstance(pending_result, dict) else None
    result_data = _restore_dsh_pending(converter, result_data)
    last_error_data = None
    current_offset = offset
    stream_error = None
    poll = None
    steer_lock = threading.RLock()
    torn_down = False
    steered = threading.Event()

    def _view(is_done: bool, status: str, data=None) -> dict:
        return {
            "offset": current_offset,
            "last_message_id": converter.last_message_id,
            "session_id": converter.session_id,
            "thread_id": converter.session_id,
            "conversation_id": converter.session_id,
            "model": converter.model,
            "is_done": is_done,
            "result_data": data,
            "usage": sum_step_usage(converter.step_usages),
            "request_usage": converter.request_usage,
            "step_usages": converter.step_usages,
            "status": status,
            "delivery_states": ledger.states,
            "input_groups": ledger.groups,
            "lifecycle_observed": ledger.lifecycle_observed,
            "has_usable_output": converter.has_usable_output,
            "pending_result": None if is_done else _dsh_pending_state(converter),
        }

    if result_data is not None:
        # A handoff carried a terminal turn: the work is already over.
        if owns_client:
            from agent.chat_target import close_owned_client
            close_owned_client(client)
        _complete_launch_group(ledger, launch_input_uuid)
        return _view(True, "error" if result_data.get("is_error") else "completed", result_data)

    try:
        tail_cmd = _build_tail_cmd(stdout_file, exit_file, offset, node=node)
        stdin_ch, stdout_ch, stderr_ch = client.exec_command(tail_cmd)

        def _kill_detached():
            nonlocal torn_down
            logger.info("interrupt watchdog (dsh detached): killing tmux session cc-{}", chat_id)
            with steer_lock:
                torn_down = True
                _kill_session_marking_self_killed(client, chat_id, node=node)
                try:
                    stdout_ch.channel.close()
                except Exception:
                    pass

        def _on_steer(text, msg_id, images=None) -> bool:
            """Deliver into the live turn; fall back to ending the turn.

            The plugin consumes steering at the next step boundary, so an
            in-flight tool call is never aborted. Without a confirmed live
            agent (pre-plugin dsh, plugin not booted, image input) the turn is
            ended instead and closeout relaunches the session.
            """
            nonlocal torn_down
            with steer_lock:
                if torn_down or not converter.session_id:
                    return False
                # The turn already produced its own terminal result, so there is
                # nothing to steer and the kill would only confuse closeout.
                if result_data is not None or last_error_data is not None:
                    return False
                if not images:
                    try:
                        live_ready = dsh_steer.ready(client, chat_id)
                    except Exception as exc:
                        logger.warning("dsh steer: readiness check failed chat_id={} message={}: {}",
                                       chat_id, msg_id, exc)
                        live_ready = False
                    if live_ready:
                        try:
                            delivered = dsh_steer.deliver(client, chat_id, msg_id, text)
                        except Exception as exc:
                            logger.warning("dsh steer: live delivery failed chat_id={} message={}: {}",
                                           chat_id, msg_id, exc)
                            # A frame may already exist; leave the message
                            # pending rather than kill and risk a duplicate.
                            return False
                        if delivered:
                            # dsh accepted it into the inbox. Record the write
                            # so a handoff does not deliver it twice; only the
                            # claim marker settles it as answered at tail end.
                            # Chain the next assistant block to this user
                            # message, as the other live steer paths do.
                            converter.last_message_id = msg_id
                            input_uuid = native_input_uuid(chat_id, msg_id)
                            ledger.mark_submitted(input_uuid, [msg_id])
                            logger.info("dsh steer: delivered live chat_id={} message={}", chat_id, msg_id)
                            return True
                        logger.info("dsh steer: no ack chat_id={} message={}; leaving pending",
                                    chat_id, msg_id)
                        return False
                if not _kill_session_marking_self_killed(client, chat_id, node=node):
                    return False
                torn_down = True
                _complete_launch_group(ledger, launch_input_uuid)
                steered.set()
                try:
                    stdout_ch.channel.close()
                except Exception:
                    pass
            logger.info("dsh steer: ended turn chat_id={} for message={}", chat_id, msg_id)
            return True

        def _settle_live_steers() -> None:
            """Promote live-steered inputs that dsh actually claimed.

            An inbox insertion only proves acceptance. A claimed message is
            answered by the running turn; a discarded or never-claimed one must
            stay unhandled so closeout relaunches it. A graceful agent teardown
            cancels with `keepInbox: false` and drops pending steering, while an
            unclean kill replays the session inbox on `--session-id`, so the
            plugin's terminal marker is the only reliable signal.
            """
            submitted = [msg_id for msg_id, state in ledger.states.items() if state == SUBMITTED]
            if not submitted:
                return
            try:
                states = dsh_steer.terminal_states(client, chat_id, submitted)
            except Exception as exc:
                logger.warning("dsh steer: settle check failed chat_id={} messages={}: {}",
                               chat_id, submitted, exc)
                return
            for msg_id, state in states.items():
                if state == "consumed":
                    ledger.observe_lifecycle({
                        "state": "completed",
                        "command_uuid": native_input_uuid(chat_id, msg_id),
                    })
                elif state == "discarded":
                    logger.info("dsh steer: dsh discarded chat_id={} message={}", chat_id, msg_id)

        poll = PollLoop(
            check_interrupted_fn=check_interrupted_fn,
            on_interrupt=_kill_detached,
            check_steer_fn=check_steer_fn,
            on_steer=_on_steer,
        )
        poll.start()

        def _read_lines():
            nonlocal last_error_data, current_offset, stream_error, torn_down
            nonlocal result_data
            try:
                for raw_line in stdout_ch:
                    line = raw_line.strip() if isinstance(raw_line, str) else raw_line.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue

                    current_offset += 1

                    if check_interrupted_fn and check_interrupted_fn():
                        with steer_lock:
                            torn_down = True
                            _kill_session_marking_self_killed(client, chat_id, node=node)
                            stdout_ch.channel.close()
                        return "interrupted"

                    if check_deadline_fn and check_deadline_fn():
                        try:
                            client.exec_command(_pkill_tail_cmd(chat_id))
                        except Exception:
                            pass
                        stdout_ch.channel.close()
                        return "deadline"

                    obj = parse_stream_line(line)
                    if not isinstance(obj, dict):
                        continue

                    produced = converter.process_line(line)
                    if message_callback:
                        for msg in produced:
                            message_callback(msg)

                    if converter.error_data is not None:
                        last_error_data = converter.error_data
                    if converter.final_data is not None:
                        result_data = converter.final_data
                        with steer_lock:
                            _complete_launch_group(ledger, launch_input_uuid)
            except (OSError, EOFError, Exception) as exc:
                if check_interrupted_fn and check_interrupted_fn():
                    return "interrupted"
                if not isinstance(exc, (OSError, EOFError)):
                    raise
                stream_error = exc

            if check_interrupted_fn and check_interrupted_fn():
                return "interrupted"
            return None

        loop = asyncio.get_event_loop()
        cancelled_result = None
        try:
            exit_reason = await loop.run_in_executor(None, _read_lines)
        except asyncio.CancelledError:
            logger.info("tail_dsh_output cancelled: chat_id={} offset={}", chat_id, current_offset)
            try:
                stdout_ch.channel.close()
            except Exception:
                pass
            cancelled_result = _view(False, "monitoring", result_data)

        poll.stop()
        _settle_live_steers()

        if cancelled_result:
            if owns_client:
                from agent.chat_target import close_owned_client
                close_owned_client(client)
            return cancelled_result

        # A segment that ends without a terminal event (a killed turn, a crash)
        # still owes the answer text it held back for `final`; a deadline keeps
        # it in the pending state for the next segment instead.
        if exit_reason is None or exit_reason == "interrupted":
            produced = converter._flush_text()
            if produced and message_callback:
                for msg in produced:
                    message_callback(msg)

        # Steer success is decided by our own teardown: `_on_steer` only tears
        # down a turn that had no terminal result yet. The process exits 1 with
        # an uninterruptible SIGTERM flush; that must not become a fatal error.
        if steered.is_set() and exit_reason != "interrupted" and result_data is None:
            _consume_self_kill_sentinel(client, chat_id)
            if owns_client:
                from agent.chat_target import close_owned_client
                close_owned_client(client)
            logger.info("tail_dsh_output: chat_id={} turn ended by steer at offset={}", chat_id, current_offset)
            return _view(True, "completed", None)

        no_result_session_alive = False
        no_result_error = None
        self_killed = False
        if exit_reason is None and result_data is None and last_error_data is None:
            self_killed = _consume_self_kill_sentinel(client, chat_id)
            if not self_killed:
                no_result_session_alive = _tmux_session_alive(client, chat_id, node=node)
                if not no_result_session_alive:
                    no_result_error = _no_result_error_message(client, chat_id, "DeepSeek Harness", stream_error, node=node)

        if owns_client:
            from agent.chat_target import close_owned_client
            close_owned_client(client)

        if exit_reason == "interrupted":
            return _view(True, "interrupted", None)

        if exit_reason == "deadline":
            return _view(False, "monitoring", result_data)

        status = "completed"
        data = result_data
        if last_error_data:
            status = "error"
            data = last_error_data
        elif result_data is None:
            if self_killed or no_result_session_alive:
                logger.warning(
                    "tail_dsh_output: chat_id={} no terminal turn but session still in play (offset={}); resuming monitoring",
                    chat_id, current_offset,
                )
                return _view(False, "monitoring", None)
            logger.warning(
                "tail_dsh_output: chat_id={} exited with no terminal turn (offset={})",
                chat_id, current_offset,
            )
            status = "error"
            data = {"is_error": True, "result": no_result_error or "DeepSeek Harness exited before producing a turn."}

        if data and data.get("is_error"):
            status = "error"
        return _view(True, status, data)

    except Exception as exc:
        logger.error("tail_dsh_output error: {} {}", type(exc).__name__, exc)
        if poll is not None:
            poll.stop()
        if owns_client:
            try:
                from agent.chat_target import close_owned_client
                close_owned_client(client)
            except Exception:
                pass
        return _view(False, "error", None)


def _complete_launch_group(ledger: InputLedger, launch_input_uuid: Optional[str]) -> None:
    """Retire the launch write when dsh finishes the turn.

    `dsh` has no command_lifecycle events. A terminal final/error is the
    evidence that the single launch prompt was consumed.
    """
    if not launch_input_uuid or launch_input_uuid not in ledger.groups:
        return
    ledger.observe_lifecycle({"state": "completed", "command_uuid": launch_input_uuid})
