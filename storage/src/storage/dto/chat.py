import json
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Union, Iterable
from datetime import datetime
from storage.util import get_utc_iso8601_timestamp

CALLBACK_FIELDS = ("phase", "verdict", "candidate", "evidence", "worktree")
CALLBACK_MARKER = "[dev-callback]"
MAX_CALLBACK_VALUE = 512
MAX_CALLBACK_LINE = 1024

_INVISIBLE_RE = re.compile(
    '[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f'
    '\u200b-\u200f\u2028-\u202f\u2060-\u206f\ufeff\ufff9-\ufffc]'
)

def _strip_invisible(s: str) -> str:
    return _INVISIBLE_RE.sub('', s)

def validate_launch_env(values: Optional[Dict[str, str]], *, strict: bool = True) -> Dict[str, str]:
    """Validate caller env at admission; filter persisted values again at launch."""
    if values is None:
        return {}
    if not isinstance(values, dict):
        raise ValueError("launch_env must be a string-to-string object")
    result = {}
    for key, value in values.items():
        valid = (
            isinstance(key, str)
            and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key)
            and not key.startswith(("Y_", "OPENAI_", "ANTHROPIC_", "CLAUDE_", "_CLAUDE_"))
            and key not in {"PATH", "HOME", "TMPDIR"}
            and isinstance(value, str)
            and "\x00" not in value
        )
        if not valid:
            if strict:
                raise ValueError(f"Invalid or reserved launch_env key: {key!r}")
            continue
        result[key] = value
    return result


def normalize_callback(callback: Optional[Dict[str, str]]) -> Optional[Dict[str, str]]:
    """Validate an optional structured dev callback object.

    Only the whitelisted fields are accepted, every value must be a non-empty
    single-line string within the length limit, and phase/verdict are required.
    The returned dict keeps the canonical field order for a deterministic marker.
    """
    if callback is None:
        return None
    if not isinstance(callback, dict):
        raise ValueError("callback must be an object")
    unknown = sorted(str(key) for key in callback if key not in CALLBACK_FIELDS)
    if unknown:
        raise ValueError(f"unknown callback field(s): {', '.join(unknown)}")
    normalized: Dict[str, str] = {}
    for key in CALLBACK_FIELDS:
        if key not in callback:
            continue
        value = callback[key]
        if not isinstance(value, str):
            raise ValueError(f"callback.{key} must be a string")
        if "\n" in value or "\r" in value:
            raise ValueError(f"callback.{key} must be a single line")
        if len(value) > MAX_CALLBACK_VALUE:
            raise ValueError(
                f"callback.{key} is longer than {MAX_CALLBACK_VALUE} characters"
            )
        if not value.strip():
            raise ValueError(f"callback.{key} must not be empty")
        normalized[key] = value
    for required in ("phase", "verdict"):
        if required not in normalized:
            raise ValueError(f"callback.{required} is required")
    line = _callback_line(normalized)
    if len(line) > MAX_CALLBACK_LINE:
        raise ValueError(f"callback marker is longer than {MAX_CALLBACK_LINE} characters")
    return normalized


def _callback_line(callback: Dict[str, str]) -> str:
    packed = json.dumps(callback, ensure_ascii=False, separators=(",", ":"))
    return f"{CALLBACK_MARKER} {packed}"


def append_callback_marker(content: str, callback: Optional[Dict[str, str]]) -> str:
    """Append the single-line dev callback marker at the end of a dispatch message.

    ``None`` leaves the message untouched so legacy dispatch messages stay
    byte-identical.
    """
    normalized = normalize_callback(callback)
    if normalized is None:
        return content
    line = _callback_line(normalized)
    return f"{content}\n{line}" if content else line


@dataclass
class ContentPart:
    text: str
    type: str = "text"

@dataclass
class Message:
    role: str
    content: Union[str, Iterable[ContentPart]]
    timestamp: str
    unix_timestamp: int
    reasoning_content: Optional[str] = None
    reasoning_effort: Optional[str] = None
    links: Optional[List[str]] = None
    images: Optional[List[str]] = None
    files: Optional[List[str]] = None
    voice: Optional[Dict] = None
    telegram_delivered_images: Optional[List[str]] = None
    model: Optional[str] = None
    provider: Optional[str] = None
    id: Optional[str] = None
    parent_id: Optional[str] = None
    server: Optional[str] = None
    tool: Optional[str] = None
    arguments: Optional[Dict[str, Union[str, int, float, bool, Dict, List]]] = None
    tool_calls: Optional[List[Dict]] = None
    tool_call_id: Optional[str] = None
    source: Optional[str] = None
    # Entry-chat (gateway record) metadata; null on ordinary chat messages.
    external_id: Optional[str] = None
    reply_route: Optional[Dict] = None
    delivery: Optional[Dict] = None

    @classmethod
    def from_dict(cls, data: Dict) -> 'Message':
        unix_timestamp = data.get('unix_timestamp')
        if unix_timestamp is None:
            dt = datetime.strptime(data['timestamp'].split('+')[0], "%Y-%m-%dT%H:%M:%S")
            unix_timestamp = int(dt.timestamp() * 1000)
        else:
            unix_timestamp = int(unix_timestamp)

        content = data['content']
        if isinstance(content, str):
            content = _strip_invisible(content)
        elif isinstance(content, list):
            content = [ContentPart(**part) if isinstance(part, dict) else part for part in content]
            for part in content:
                if isinstance(part, ContentPart):
                    part.text = _strip_invisible(part.text)

        return cls(
            role=data['role'],
            content=content,
            reasoning_content=data.get('reasoning_content'),
            reasoning_effort=data.get('reasoning_effort'),
            timestamp=data['timestamp'],
            unix_timestamp=unix_timestamp,
            provider=data.get('provider'),
            links=data.get('links'),
            images=data.get('images'),
            files=data.get('files'),
            voice=data.get('voice'),
            telegram_delivered_images=data.get('telegram_delivered_images') or [],
            model=data.get('model'),
            id=data.get('id'),
            parent_id=data.get('parent_id'),
            server=data.get('server'),
            tool=data.get('tool'),
            arguments=data.get('arguments'),
            tool_calls=data.get('tool_calls'),
            tool_call_id=data.get('tool_call_id'),
            source=data.get('source'),
            external_id=data.get('external_id'),
            reply_route=data.get('reply_route'),
            delivery=data.get('delivery'),
        )

    def to_dict(self) -> Dict:
        if isinstance(self.content, list):
            content = [{'type': part.type, 'text': part.text} for part in self.content]
        else:
            content = self.content

        result = {
            'role': self.role,
            'content': content,
            'timestamp': self.timestamp,
            'unix_timestamp': self.unix_timestamp
        }
        if self.reasoning_content is not None:
            result['reasoning_content'] = self.reasoning_content
        if self.reasoning_effort is not None:
            result['reasoning_effort'] = self.reasoning_effort
        if self.id is not None:
            result['id'] = self.id
        if self.parent_id is not None:
            result['parent_id'] = self.parent_id
        if self.links is not None:
            result['links'] = self.links
        if self.images is not None:
            result['images'] = self.images
        if self.files is not None:
            result['files'] = self.files
        if self.voice is not None:
            result['voice'] = self.voice
        if self.telegram_delivered_images is not None:
            result['telegram_delivered_images'] = self.telegram_delivered_images
        if self.model is not None:
            result['model'] = self.model
        if self.provider is not None:
            result['provider'] = self.provider
        if self.server is not None:
            result['server'] = self.server
        if self.tool is not None:
            result['tool'] = self.tool
        if self.arguments is not None:
            result['arguments'] = self.arguments
        if self.tool_calls is not None:
            result['tool_calls'] = self.tool_calls
        if self.tool_call_id is not None:
            result['tool_call_id'] = self.tool_call_id
        if self.source is not None:
            result['source'] = self.source
        if self.external_id is not None:
            result['external_id'] = self.external_id
        if self.reply_route is not None:
            result['reply_route'] = self.reply_route
        if self.delivery is not None:
            result['delivery'] = self.delivery
        return result

@dataclass
class Chat:
    id: str
    create_time: str
    update_time: str
    messages: List[Message]
    external_id: Optional[str] = None
    backend: Optional[str] = None  # "llm" or "claude_code"
    # Version pin for a backend that supports versioned installs (dsh only),
    # set when the chat is created; NULL keeps the node's default binary.
    backend_version: Optional[str] = None
    # The version the worker probed on the node when the pinned launch started.
    backend_version_launched: Optional[str] = None
    bot_name: Optional[str] = None
    # Imported archive provenance ('codex_desktop'); None on ordinary chats (todo 4988).
    origin: Optional[str] = None
    tier: Optional[str] = None  # resolved tier at dispatch time (tier0/tier1/tier2/tier3)
    content_hash: Optional[str] = None
    origin_chat_id: Optional[str] = None
    origin_message_id: Optional[str] = None
    selected_message_id: Optional[str] = None  # messages form a tree; this selects the active leaf node for retry/branching
    topic: Optional[str] = None  # inert legacy metadata
    role: Optional[str] = None
    # Root-only write-once identity: 'general' or a module slug (todo 4959).
    manager_identity: Optional[str] = None
    skill: Optional[str] = None  # capability the session loads (independent of role)
    # JSON-only SHA-256 of the active skill's SKILL.md recorded after the last
    # successful launch (todo 5222); a resumed launch reloads on mismatch.
    loaded_skill_sha: Optional[str] = None
    trace_id: Optional[str] = None
    routine_id: Optional[str] = None  # set when chat was fired by a routine
    work_dir: Optional[str] = None
    execution_target: Optional[str] = None  # sticky vm_config node name; None/ec2 = default
    provider_route: Optional[str] = None  # failover-pinned provider route; None = hashed
    # JSON-only provenance for an explicit creation-time `--provider` pin; legacy
    # rows without it read as False (automatic pin, eligible for failover).
    provider_route_explicit: bool = False
    inline_action: Optional[str] = None  # `/api/inline` action manifest id; None = legacy client
    launch_env: Optional[Dict[str, str]] = None  # JSON-only, fixed at chat creation
    interrupted: bool = False
    running: bool = False
    # Run reservation identity. `run_seq` is bumped by whoever makes this chat
    # busy (an idle acceptance, or a closeout that still owes a continuation);
    # `run_claimed_seq` is set by the worker that actually entered that run. A
    # duplicate queue delivery therefore finds the sequence already claimed
    # instead of starting a second backend behind a `running` check.
    # `run_claimed_at` is the epoch-seconds start of that claim; a redelivered
    # queue message may recover a claim only once it is stale and no detached
    # process was registered for the run.
    run_seq: int = 0
    run_claimed_seq: int = 0
    run_claimed_at: float = 0.0
    closeout_receipt: Optional[Dict] = None
    post_hooks: Optional[List[Dict]] = None
    # Live context of the latest complete main-model request. These four plus
    # context_window feed used_tokens() and the handoff reminder; they are not
    # session spend.
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    cache_read_input_tokens: Optional[int] = None
    cache_creation_input_tokens: Optional[int] = None
    context_window: Optional[int] = None
    context_usage_source: Optional[str] = None
    # Aware ISO8601 observation time for the same final-request counters
    # (`main_request`, `codex_request`, `pi_request` or `dsh_request`). JSON
    # only: legacy rows omit it and stay valid for size, unknown for age.
    context_usage_requested_at: Optional[str] = None
    # Aware ISO8601 time of the one user-facing resume-gate crossing notice
    # (todo 4648 P4). JSON only; a chat that already crossed never notifies
    # again, and an undeliverable notice clears it for the next accepted send.
    handoff_notified_at: Optional[str] = None
    # Aware ISO8601 time of the one machine handoff turn enqueued for a settled
    # chat inside the gate headroom (todo 4648 P3). JSON only; it both dedupes
    # that turn and records when it was owed.
    handoff_dispatch_at: Optional[str] = None
    # Cumulative modelUsage for this session. Its scope follows the CLI:
    # current launch on 2.1.259, prior launches included on 2.1.280. Spend
    # only, never a context estimate.
    cumulative_input_tokens: Optional[int] = None
    cumulative_output_tokens: Optional[int] = None
    cumulative_cache_read_input_tokens: Optional[int] = None
    cumulative_cache_creation_input_tokens: Optional[int] = None

    @classmethod
    def from_dict(cls, data: Dict) -> 'Chat':
        return cls(
            id=data['id'],
            create_time=data['create_time'],
            update_time=data['update_time'],
            messages=sorted(
                [Message.from_dict(m) for m in data['messages'] if m['role'] != 'system'],
                key=lambda x: (x.unix_timestamp)
            ),
            external_id=data.get('external_id'),
            backend=data.get('backend'),
            backend_version=data.get('backend_version'),
            backend_version_launched=data.get('backend_version_launched'),
            bot_name=data.get('bot_name'),
            origin=data.get('origin'),
            tier=data.get('tier'),
            content_hash=data.get('content_hash'),
            origin_chat_id=data.get('origin_chat_id'),
            origin_message_id=data.get('origin_message_id') or data.get('selected_message_id'),
            selected_message_id=data.get('selected_message_id'),
            topic=data.get('topic'),
            role=data.get('role'),
            manager_identity=data.get('manager_identity'),
            skill=data.get('skill'),
            loaded_skill_sha=data.get('loaded_skill_sha'),
            trace_id=data.get('trace_id'),
            routine_id=data.get('routine_id'),
            work_dir=data.get('work_dir'),
            execution_target=data.get('execution_target'),
            provider_route=data.get('provider_route'),
            provider_route_explicit=bool(data.get('provider_route_explicit', False)),
            inline_action=data.get('inline_action'),
            launch_env=data.get('launch_env'),
            interrupted=data.get('interrupted', False),
            running=data.get('running', False),
            run_seq=data.get('run_seq', 0),
            run_claimed_seq=data.get('run_claimed_seq', 0),
            run_claimed_at=float(data.get('run_claimed_at') or 0),
            closeout_receipt=data.get('closeout_receipt'),
            post_hooks=data.get('post_hooks'),
            input_tokens=data.get('input_tokens'),
            output_tokens=data.get('output_tokens'),
            cache_read_input_tokens=data.get('cache_read_input_tokens'),
            cache_creation_input_tokens=data.get('cache_creation_input_tokens'),
            context_window=data.get('context_window'),
            context_usage_source=data.get('context_usage_source'),
            context_usage_requested_at=data.get('context_usage_requested_at')
            if isinstance(data.get('context_usage_requested_at'), str) else None,
            handoff_notified_at=data.get('handoff_notified_at')
            if isinstance(data.get('handoff_notified_at'), str) else None,
            handoff_dispatch_at=data.get('handoff_dispatch_at')
            if isinstance(data.get('handoff_dispatch_at'), str) else None,
            cumulative_input_tokens=data.get('cumulative_input_tokens'),
            cumulative_output_tokens=data.get('cumulative_output_tokens'),
            cumulative_cache_read_input_tokens=data.get('cumulative_cache_read_input_tokens'),
            cumulative_cache_creation_input_tokens=data.get('cumulative_cache_creation_input_tokens'),
        )

    def to_dict(self) -> Dict:
        result = {
            'create_time': self.create_time,
            'id': self.id,
            'update_time': self.update_time,
            'messages': [m.to_dict() for m in self.messages]
        }
        if self.external_id is not None:
            result['external_id'] = self.external_id
        if self.backend is not None:
            result['backend'] = self.backend
        if self.backend_version is not None:
            result['backend_version'] = self.backend_version
        if self.backend_version_launched is not None:
            result['backend_version_launched'] = self.backend_version_launched
        if self.bot_name is not None:
            result['bot_name'] = self.bot_name
        if self.origin is not None:
            result['origin'] = self.origin
        if self.tier is not None:
            result['tier'] = self.tier
        if self.content_hash is not None:
            result['content_hash'] = self.content_hash
        if self.origin_chat_id is not None:
            result['origin_chat_id'] = self.origin_chat_id
        if self.origin_message_id is not None:
            result['origin_message_id'] = self.origin_message_id
        if self.selected_message_id is not None:
            result['selected_message_id'] = self.selected_message_id
        if self.role is not None:
            result['role'] = self.role
        if self.manager_identity is not None:
            result['manager_identity'] = self.manager_identity
        if self.topic is not None:
            result['topic'] = self.topic
        if self.skill is not None:
            result['skill'] = self.skill
        if self.loaded_skill_sha is not None:
            result['loaded_skill_sha'] = self.loaded_skill_sha
        if self.trace_id is not None:
            result['trace_id'] = self.trace_id
        if self.routine_id is not None:
            result['routine_id'] = self.routine_id
        if self.work_dir is not None:
            result['work_dir'] = self.work_dir
        if self.execution_target is not None:
            result['execution_target'] = self.execution_target
        if self.provider_route is not None:
            result['provider_route'] = self.provider_route
        if self.provider_route_explicit:
            result['provider_route_explicit'] = self.provider_route_explicit
        if self.inline_action is not None:
            result['inline_action'] = self.inline_action
        if self.launch_env is not None:
            result['launch_env'] = self.launch_env
        if self.interrupted:
            result['interrupted'] = self.interrupted
        if self.running:
            result['running'] = self.running
        if self.run_seq:
            result['run_seq'] = self.run_seq
        if self.run_claimed_seq:
            result['run_claimed_seq'] = self.run_claimed_seq
        if self.run_claimed_at:
            result['run_claimed_at'] = self.run_claimed_at
        if self.closeout_receipt is not None:
            result['closeout_receipt'] = self.closeout_receipt
        if self.post_hooks:
            result['post_hooks'] = self.post_hooks
        if self.input_tokens is not None:
            result['input_tokens'] = self.input_tokens
        if self.output_tokens is not None:
            result['output_tokens'] = self.output_tokens
        if self.cache_read_input_tokens is not None:
            result['cache_read_input_tokens'] = self.cache_read_input_tokens
        if self.cache_creation_input_tokens is not None:
            result['cache_creation_input_tokens'] = self.cache_creation_input_tokens
        if self.context_window is not None:
            result['context_window'] = self.context_window
        if self.context_usage_source is not None:
            result['context_usage_source'] = self.context_usage_source
        if self.context_usage_requested_at:
            result['context_usage_requested_at'] = self.context_usage_requested_at
        if self.handoff_notified_at:
            result['handoff_notified_at'] = self.handoff_notified_at
        if self.handoff_dispatch_at:
            result['handoff_dispatch_at'] = self.handoff_dispatch_at
        if self.cumulative_input_tokens is not None:
            result['cumulative_input_tokens'] = self.cumulative_input_tokens
        if self.cumulative_output_tokens is not None:
            result['cumulative_output_tokens'] = self.cumulative_output_tokens
        if self.cumulative_cache_read_input_tokens is not None:
            result['cumulative_cache_read_input_tokens'] = self.cumulative_cache_read_input_tokens
        if self.cumulative_cache_creation_input_tokens is not None:
            result['cumulative_cache_creation_input_tokens'] = self.cumulative_cache_creation_input_tokens
        return result

    def prompt_tokens(self) -> Optional[int]:
        if self.context_usage_source not in ("main_request", "codex_request", "pi_request", "dsh_request"):
            return None
        counters = (self.input_tokens, self.cache_read_input_tokens, self.cache_creation_input_tokens)
        if any(not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in counters):
            return None
        return sum(counters)

    def used_tokens(self) -> int:
        return (
            (self.input_tokens or 0)
            + (self.output_tokens or 0)
            + (self.cache_read_input_tokens or 0)
            + (self.cache_creation_input_tokens or 0)
        )

    def context_usage_ratio(self) -> Optional[float]:
        if not self.context_window:
            return None
        return self.used_tokens() / self.context_window

    def update_messages(self, messages: List[Message]) -> None:
        self.messages = sorted(
            [msg for msg in messages if msg.role != 'system'],
            key=lambda x: (x.unix_timestamp)
        )
        self.update_time = get_utc_iso8601_timestamp()


def trailing_user_messages(messages: List[Message]) -> List[Message]:
    """Return user messages that have not yet received a non-user response."""
    trailing = []
    for msg in reversed(messages):
        if msg.role != 'user':
            break
        trailing.append(msg)
    trailing.reverse()
    return trailing
