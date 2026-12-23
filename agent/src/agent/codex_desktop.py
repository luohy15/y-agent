"""Convert a Codex Desktop thread export into a read-only y-agent chat archive.

Todo 4988. The export format is produced by `scripts/codex_desktop_export.py`:
thread metadata from `state_5.sqlite` plus `thread_items` ordered by
`rollout_ordinal`. Reasoning and injected environment context are dropped;
text, assistant messages and every tool call/result are preserved.
"""

from __future__ import annotations

import json
import posixpath
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from storage.dto.chat import Chat, Message
from storage.util import format_utc_iso8601

CODEX_DESKTOP_ORIGIN = "codex_desktop"
CODEX_DESKTOP_BACKEND = "codex"
MAC_EXECUTION_TARGET = "mac"

_MAC_ASSETS_ROOT = "/Users/roy/luohy15/assets"
_TASK_DIR_RE = re.compile(r"^(\d+)-[a-z0-9][a-z0-9-]*$")
_PROMPT_PATH_RE = re.compile(r"(?:assets|Downloads)/(\d+-[a-z0-9][a-z0-9-]*)")
_SHELL_WRAPPER_RE = re.compile(
    r"^(/\S+/(?:bash|zsh|sh|fish|dash))\s+-\w*c\s+(.+)$",
    re.DOTALL,
)


@dataclass
class CodexDesktopArchive:
    chat: Chat
    title: str
    thread_id: str
    work_dir: Optional[str]
    item_count: int
    message_count: int
    created_at_ms: int
    updated_at_ms: int


def todo_id_from_cwd(cwd: Optional[str]) -> Optional[Tuple[str, str]]:
    """Return `(todo_id, matched_by)` for a Mac workspace task directory.

    Only `/Users/roy/luohy15/assets/<id>-<slug>` (or a nested directory under
    it) matches; nested paths report `cwd_ancestor`.
    """
    if not isinstance(cwd, str) or not cwd.strip():
        return None
    normalized = posixpath.normpath(cwd.strip())
    root = _MAC_ASSETS_ROOT
    if normalized != root and not normalized.startswith(root + "/"):
        return None
    relative = normalized[len(root):].strip("/")
    if not relative:
        return None
    parts = relative.split("/")
    match = _TASK_DIR_RE.match(parts[0])
    if not match:
        return None
    matched_by = "cwd" if len(parts) == 1 else "cwd_ancestor"
    return match.group(1), matched_by


def prompt_todo_ids(texts: Iterable[str]) -> List[str]:
    """Return todo ids referenced as `assets|Downloads/<id>-<slug>` in texts."""
    found: List[str] = []
    for text in texts:
        if not isinstance(text, str) or not text:
            continue
        for match in _PROMPT_PATH_RE.finditer(text):
            segment = _TASK_DIR_RE.match(match.group(1))
            if segment:
                found.append(segment.group(1))
    return found


def _valid_ms(value) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value <= 0:
        return None
    return int(value)


def _thread_ms(thread: Dict[str, Any], key: str, seconds_key: str) -> Optional[int]:
    ms = _valid_ms(thread.get(key))
    if ms is not None:
        return ms
    seconds = _valid_ms(thread.get(seconds_key))
    return seconds * 1000 if seconds is not None else None


def _iso(ms: int) -> str:
    return format_utc_iso8601(datetime.fromtimestamp(ms / 1000, tz=timezone.utc))


def _message_id(ordinal: Any, suffix: str) -> str:
    return f"msg_cdx_{ordinal}_{suffix}"


def _tool_call_id(ordinal: Any, item: Dict[str, Any]) -> str:
    item_id = item.get("id")
    if isinstance(item_id, str) and item_id:
        return item_id
    return f"call_cdx_{ordinal}"


def _normalize_arguments(value) -> Dict[str, Any]:
    if isinstance(value, dict):
        return value
    if value is None:
        return {}
    return {"value": value}


def _message(role: str, content: str, stamp_ms: int, *, message_id: str,
             model: Optional[str] = None, **extra) -> Message:
    data: Dict[str, Any] = {
        "role": role,
        "content": content,
        "timestamp": _iso(stamp_ms),
        "unix_timestamp": stamp_ms,
        "id": message_id,
    }
    if role == "assistant":
        data["provider"] = "codex"
        if model:
            data["model"] = model
    data.update(extra)
    return Message.from_dict(data)


def _strip_shell_wrapper(command: str) -> str:
    match = _SHELL_WRAPPER_RE.match(command)
    if not match:
        return command
    inner = match.group(2)
    if (inner.startswith("'") and inner.endswith("'")) or (
        inner.startswith('"') and inner.endswith('"')
    ):
        inner = inner[1:-1]
    return inner


def _user_text(item: Dict[str, Any]) -> Optional[str]:
    content = item.get("content")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
            elif isinstance(part, str):
                parts.append(part)
        text = "".join(parts)
    else:
        return None
    stripped = text.strip()
    if not stripped or stripped.startswith("<environment_context>"):
        return None
    return text


def _assistant_text(item: Dict[str, Any]) -> Optional[str]:
    for key in ("text", "content"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def _mcp_result_text(item: Dict[str, Any]) -> str:
    result = item.get("result")
    parts: List[str] = []
    if isinstance(result, dict):
        content = result.get("content")
        if isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                kind = part.get("type")
                if kind == "text":
                    parts.append(str(part.get("text") or ""))
                elif kind == "image":
                    parts.append("[image omitted]")
    if not parts:
        error = item.get("error")
        if error:
            parts.append(error if isinstance(error, str) else json.dumps(error, ensure_ascii=False))
        elif result is not None:
            parts.append(json.dumps(result, ensure_ascii=False))
    return "\n\n".join(parts)


def _mcp_tool_name(item: Dict[str, Any]) -> str:
    server = item.get("server")
    tool = item.get("tool")
    if isinstance(server, str) and server and isinstance(tool, str) and tool:
        return f"{server}.{tool}"
    if isinstance(tool, str) and tool:
        return tool
    if isinstance(server, str) and server:
        return server
    return "mcpToolCall"


def _command_output(item: Dict[str, Any]) -> str:
    output = item.get("aggregatedOutput")
    if output is None:
        output = item.get("aggregated_output")
    if output is None:
        output = item.get("output", "")
    if not isinstance(output, str):
        output = json.dumps(output, ensure_ascii=False) if output is not None else ""
    exit_code = item.get("exitCode", item.get("exit_code"))
    status = item.get("status")
    if exit_code not in (None, 0) or (status and status != "completed"):
        parts = []
        if exit_code is not None:
            parts.append(f"exit_code={exit_code}")
        if status:
            parts.append(f"status={status}")
        suffix = f"[codex command {' '.join(parts)}]"
        return f"{output.rstrip()}\n{suffix}" if output else suffix
    return output


def _file_change_arguments(item: Dict[str, Any]) -> Dict[str, Any]:
    changes = item.get("changes") if isinstance(item.get("changes"), list) else []
    first_path = ""
    for change in changes:
        if isinstance(change, dict):
            candidate = change.get("path") or change.get("file_path") or ""
            if candidate:
                first_path = str(candidate)
                break
    if not first_path:
        first_path = str(item.get("file_path") or item.get("path") or "")
    args: Dict[str, Any] = {"file_path": first_path}
    if first_path:
        args["path"] = first_path
    if changes:
        args["changes"] = changes
    return args


def _file_change_result(item: Dict[str, Any]) -> str:
    changes = item.get("changes") if isinstance(item.get("changes"), list) else []
    diffs = [
        str(change.get("diff"))
        for change in changes
        if isinstance(change, dict) and change.get("diff")
    ]
    if diffs:
        return "\n\n".join(diffs)
    for key in ("diff", "content"):
        value = item.get(key)
        if isinstance(value, str) and value:
            return value
    if changes:
        return json.dumps(changes, ensure_ascii=False)
    return ""


def _web_search_arguments(item: Dict[str, Any]) -> Dict[str, Any]:
    action = item.get("action") if isinstance(item.get("action"), dict) else {}
    query = item.get("query") or action.get("query") or ""
    args: Dict[str, Any] = {"query": query}
    queries = action.get("queries")
    if isinstance(queries, list) and queries:
        args["queries"] = queries
    return args


def _web_search_result(item: Dict[str, Any]) -> str:
    results = item.get("results")
    if not isinstance(results, list):
        return "" if results is None else json.dumps(results, ensure_ascii=False)
    blocks: List[str] = []
    for result in results:
        if not isinstance(result, dict):
            blocks.append(str(result))
            continue
        lines = [
            str(value)
            for value in (
                result.get("title"),
                result.get("url"),
                result.get("domain"),
                result.get("snippet"),
            )
            if value
        ]
        blocks.append("\n".join(lines) if lines else json.dumps(result, ensure_ascii=False))
    return "\n\n".join(blocks)


def _append_tool_call(messages: List[Message], ordinal: Any, stamp_ms: int,
                      item: Dict[str, Any], name: str, arguments: Dict[str, Any],
                      content: str, *, model: Optional[str]) -> None:
    tool_call_id = _tool_call_id(ordinal, item)
    messages.append(_message(
        "assistant", "", stamp_ms,
        message_id=_message_id(ordinal, "call"),
        model=model,
        tool_calls=[{
            "id": tool_call_id,
            "type": "function",
            "function": {
                "name": name,
                "arguments": json.dumps(arguments, ensure_ascii=False, default=str),
            },
            "status": "approved",
        }],
    ))
    messages.append(_message(
        "tool", content, stamp_ms,
        message_id=_message_id(ordinal, "result"),
        tool=name,
        arguments=arguments,
        tool_call_id=tool_call_id,
    ))


def convert_codex_desktop_export(export: Dict[str, Any]) -> CodexDesktopArchive:
    """Convert one export payload from `scripts/codex_desktop_export.py`."""
    if not isinstance(export, dict):
        raise ValueError("export must be a JSON object")
    thread = export.get("thread")
    items = export.get("items")
    if not isinstance(thread, dict):
        raise ValueError("export missing thread metadata")
    if not isinstance(items, list):
        raise ValueError("export missing items list")
    thread_id = thread.get("id")
    if not isinstance(thread_id, str) or not thread_id.strip():
        raise ValueError("export missing thread.id")
    thread_id = thread_id.strip()

    work_dir = thread.get("cwd") if isinstance(thread.get("cwd"), str) else None
    model = thread.get("model") if isinstance(thread.get("model"), str) else None
    created_ms = _thread_ms(thread, "created_at_ms", "created_at")
    updated_ms = _thread_ms(thread, "updated_at_ms", "updated_at")

    ordered = sorted(
        (entry for entry in items if isinstance(entry, dict)),
        key=lambda entry: entry.get("ordinal") if isinstance(entry.get("ordinal"), int) else 0,
    )
    messages: List[Message] = []
    last_ms = created_ms or updated_ms or 0
    for entry in ordered:
        ordinal = entry.get("ordinal")
        item = entry.get("item")
        item_type = entry.get("type") or (item.get("type") if isinstance(item, dict) else None)
        if not isinstance(item, dict):
            continue
        stamp_ms = _valid_ms(entry.get("created_at_ms")) or last_ms
        if stamp_ms:
            last_ms = stamp_ms

        if item_type == "userMessage":
            text = _user_text(item)
            if text is not None:
                messages.append(_message(
                    "user", text, stamp_ms, message_id=_message_id(ordinal, "user"),
                ))
        elif item_type == "agentMessage":
            text = _assistant_text(item)
            if text is not None:
                messages.append(_message(
                    "assistant", text, stamp_ms, message_id=_message_id(ordinal, "assistant"),
                    model=model,
                ))
        elif item_type == "mcpToolCall":
            name = _mcp_tool_name(item)
            _append_tool_call(
                messages, ordinal, stamp_ms, item, name,
                _normalize_arguments(item.get("arguments")),
                _mcp_result_text(item), model=model,
            )
        elif item_type == "commandExecution":
            command = _strip_shell_wrapper(str(item.get("command") or ""))
            arguments = {"command": command}
            _append_tool_call(
                messages, ordinal, stamp_ms, item, "Bash", arguments,
                _command_output(item), model=model,
            )
        elif item_type == "fileChange":
            arguments = _file_change_arguments(item)
            _append_tool_call(
                messages, ordinal, stamp_ms, item, "Edit", arguments,
                _file_change_result(item), model=model,
            )
        elif item_type == "webSearch":
            arguments = _web_search_arguments(item)
            _append_tool_call(
                messages, ordinal, stamp_ms, item, "webSearch", arguments,
                _web_search_result(item), model=model,
            )
        elif item_type == "imageView":
            path = str(item.get("path") or "")
            arguments = {"path": path}
            _append_tool_call(
                messages, ordinal, stamp_ms, item, "imageView", arguments,
                f"Image: {path}" if path else "", model=model,
            )
        # reasoning, contextCompaction, sleep and unknown item types are skipped.

    if not messages and created_ms is None:
        created_ms = 0
    if not created_ms:
        created_ms = min((m.unix_timestamp for m in messages), default=0)
    if not updated_ms:
        updated_ms = max((m.unix_timestamp for m in messages), default=created_ms)
    if not created_ms:
        raise ValueError("export has no thread timestamps and no messages")

    messages.sort(key=lambda m: m.unix_timestamp)
    title = thread.get("title") if isinstance(thread.get("title"), str) else ""
    if not title.strip():
        name = thread.get("name") if isinstance(thread.get("name"), str) else ""
        title = name.strip()

    chat = Chat(
        id="",
        create_time=_iso(created_ms),
        update_time=_iso(updated_ms),
        messages=messages,
        external_id=thread_id,
        backend=CODEX_DESKTOP_BACKEND,
        origin=CODEX_DESKTOP_ORIGIN,
        work_dir=work_dir,
        execution_target=MAC_EXECUTION_TARGET,
    )
    return CodexDesktopArchive(
        chat=chat,
        title=title.strip(),
        thread_id=thread_id,
        work_dir=work_dir,
        item_count=len(items),
        message_count=len(messages),
        created_at_ms=created_ms,
        updated_at_ms=updated_ms,
    )
