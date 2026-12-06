"""OpenRouter response normalization and cost spool for a headless dsh turn.

dsh's native Messages adapter rejects OpenRouter's null cache counters
(`cache_read_input_tokens` / `cache_creation_input_tokens`) with
`MALFORMED_RESPONSE` before any text arrives, and it drops the provider's
reported cost. The staged OpenRouter usage plugin (`dsh-openrouter-usage`,
staged as `cc-<chat_id>-openrouter.mjs`, todo 4583 / 4597) wraps the turn's
fetch: it rewrites those two usage fields to 0 on OpenRouter Messages event
streams, adds `x-session-id`, and appends each billed request's reported cost
to a per-chat spool this module names. The provider route, request shape and
model stay unchanged.

The plugin and the spool are staged beside the launch patch, so the launch
patch names the plugin with a `./` name anchored by the dsh loader (the same
scheme as the live-steer plugin) and passes the spool path as its config. Its
bytes come from the launch's overrides bundle (todo 4598,
`agent.dsh_overrides`); this module only names, places and reads them.
"""

import json
from typing import Optional


def plugin_path(chat_id: str) -> str:
    return f"/tmp/cc-{chat_id}-openrouter.mjs"


def cost_path(chat_id: str) -> str:
    """The per-chat cost spool the plugin appends one billed request per line."""
    return f"/tmp/cc-{chat_id}-openrouter-cost.jsonl"


def install(client, chat_id: str, source: bytes) -> None:
    """Stage the plugin bytes and reset this launch's cost spool."""
    sftp = client.open_sftp()
    try:
        with sftp.open(plugin_path(chat_id), "wb") as f:
            f.write(source)
        # A new launch starts a fresh spool: a previous turn's cost must never
        # be attributed to this one, including on a route that does not insert
        # the plugin (an empty source stages it inert).
        with sftp.open(cost_path(chat_id), "wb") as f:
            f.write(b"")
    finally:
        sftp.close()


def read_reported_cost(client, chat_id: str, since_ms: int = 0) -> Optional[float]:
    """Sum the costs the plugin reported for this chat, or None when there are none.

    One JSON line per billed request. A malformed line, or one older than
    `since_ms` (the turn's launch, with a clock-skew allowance), is skipped.
    Any read failure returns None so closeout keeps the catalog estimate.
    """
    if client is None:
        return None
    sftp = client.open_sftp()
    try:
        with sftp.open(cost_path(chat_id), "rb") as f:
            raw = f.read()
    except OSError:
        return None
    finally:
        sftp.close()
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    total = 0.0
    found = False
    for line in raw.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        at = entry.get("at")
        cost = entry.get("cost")
        if isinstance(at, bool) or not isinstance(at, (int, float)):
            continue
        if isinstance(cost, bool) or not isinstance(cost, (int, float)) or cost < 0:
            continue
        if at < since_ms:
            continue
        total += cost
        found = True
    return total if found else None
