"""Build and atomically merge pi provider metadata; credentials stay in launch env."""

import json

from agent.claude_code import _shell_quote, _ssh_exec
from storage.dto.bot import effective_effort_levels, provider_base_url

PI_THINKING_LEVELS = ("off", "minimal", "low", "medium", "high", "xhigh", "max")
# OpenCode Go's Anthropic mount accepts adaptive thinking with output_config.effort
# (low/high/max probed, todo 4961); declared reasoning models use that shape.
PI_ADAPTIVE_THINKING_COMPAT = {"forceAdaptiveThinking": True}


def build_pi_provider(bot, entry, model, context_window=None):
    api_key = ((entry or {}).get("api_key") or getattr(bot, "api_key", None) or "").strip()
    base_url = provider_base_url((entry or {}).get("base_url") or bot.base_url, "pi", api_key)
    if not base_url or not api_key or not model:
        raise ValueError("pi requires base_url, api_key and model (no host config fallback)")
    definition = {
        "id": model, "name": model, "reasoning": False, "input": ["text", "image"],
        "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
    }
    declared = effective_effort_levels(bot)
    if declared:
        definition["reasoning"] = True
        definition["thinkingLevelMap"] = {
            level: level if level in declared and level not in ("off", "minimal") else None
            for level in PI_THINKING_LEVELS
        }
        definition["compat"] = dict(PI_ADAPTIVE_THINKING_COMPAT)
    if context_window:
        definition["contextWindow"] = context_window
    # pi requires maxTokens; align with dsh's 256k output ceiling while never
    # exceeding a smaller declared context window (todo 4961).
    definition["maxTokens"] = min(256000, context_window) if context_window else 256000
    name = f"y-{bot.name}"
    return name, {
        "baseUrl": base_url, "api": "anthropic-messages", "authHeader": True,
        "apiKey": "$Y_PI_API_KEY", "models": [definition],
    }


def stage_pi_provider(client, provider, agent_dir=None):
    """Serialize concurrent merges on the node and atomically replace models.json.

    No key is sent in this payload. A malformed existing file fails closed;
    unrelated providers/settings are preserved. The CLI uses the same default
    PI_CODING_AGENT_DIR (or ~/.pi/agent) as this remote setup.
    """
    if not provider:
        raise ValueError("pi provider metadata is required")
    payload = json.dumps(provider)
    script = f"provider_payload = {payload!r}\nagent_dir = {agent_dir!r}\n" + '''import fcntl, json, os, tempfile
from pathlib import Path
root = Path(agent_dir or os.environ.get("PI_CODING_AGENT_DIR") or Path.home() / ".pi" / "agent")
root.mkdir(parents=True, exist_ok=True)
with (root / ".y-models.lock").open("a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    path = root / "models.json"
    data = json.loads(path.read_text()) if path.exists() else {}
    name, provider = json.loads(provider_payload)
    data.setdefault("providers", {})[name] = provider
    fd, tmp = tempfile.mkstemp(prefix=".y-models-", dir=root)
    try:
        with os.fdopen(fd, "w") as out:
            json.dump(data, out)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
print("Y_PI_MODELS_OK")
'''
    result = _ssh_exec(client, "python3 -c " + _shell_quote(script))
    if result.strip() != "Y_PI_MODELS_OK":
        raise RuntimeError("pi models.json staging failed")
