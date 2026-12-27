"""OpenRouter response normalization and observation spool for a headless dsh turn.

dsh's native Messages adapter rejects OpenRouter's null cache counters
(`cache_read_input_tokens` / `cache_creation_input_tokens`) with
`MALFORMED_RESPONSE` before any text arrives, and it drops the provider's
reported cost. The staged OpenRouter usage plugin (`dsh-openrouter-usage`,
staged as `cc-<chat_id>-openrouter.mjs`, todo 4583 / 4597) wraps the turn's
fetch: it rewrites those two usage fields to 0 on OpenRouter Messages event
streams, adds `x-session-id`, and appends each billed request's reported cost
to a per-chat spool this module names. Since todo 4758 it also appends the
provider endpoint the response metadata says served the request, so the
ledger can record a per-request upstream. The provider route, request shape
and model stay unchanged apart from the metadata request header the plugin
sets.

The plugin and the spool are staged beside the launch patch, so the launch
patch names the plugin with a `./` name anchored by the dsh loader (the same
scheme as the live-steer plugin) and passes the spool path as its config. Its
bytes come from the launch's overrides bundle (todo 4598,
`agent.dsh_overrides`); this module only names, places and reads them.
"""

import json
from datetime import datetime, timezone
from typing import Optional

# A spool line is stamped by the node's clock (`Date.now()`), while a step start
# is stamped by the worker when it reads `step_start`, on another machine's
# near-true clock. Both are NTP-synced, so this absorbs the residual skew plus a
# late write or a missing step duration. The window only extends toward the
# step's end: a step start read later than the line drops that line (or leaves
# it on the previous step), so skew can under-cover but never attribute a line
# to a farther step.
PROVIDER_MATCH_TOLERANCE_MS = 2_000


def plugin_path(chat_id: str) -> str:
    return f"/tmp/cc-{chat_id}-openrouter.mjs"


def cost_path(chat_id: str) -> str:
    """The per-chat observation spool the plugin appends one event per line."""
    return f"/tmp/cc-{chat_id}-openrouter-cost.jsonl"


def install(client, chat_id: str, source: bytes) -> None:
    """Stage the plugin bytes and reset this launch's observation spool."""
    sftp = client.open_sftp()
    try:
        with sftp.open(plugin_path(chat_id), "wb") as f:
            f.write(source)
        # A new launch starts a fresh spool: a previous turn's cost or provider
        # must never be attributed to this one, including on a route that does
        # not insert the plugin (an empty source stages it inert).
        with sftp.open(cost_path(chat_id), "wb") as f:
            f.write(b"")
    finally:
        sftp.close()


def read_spool_entries(client, chat_id: str, since_ms: int = 0) -> Optional[list[dict]]:
    """The spool rows appended during this launch, or None when unreadable.

    Two line kinds share the file: a billed request's cost (`{"at", "cost"}`)
    and the provider endpoint that served it (`{"at", "provider",
    "generation_id"}`); a later plugin may carry both on one line. A row is
    kept when it has a usable `at` plus at least one of those fields, so
    either shape is read. A malformed line, or one older than `since_ms` (the
    turn's launch, with a clock-skew allowance), is skipped. Any read failure
    returns None rather than an empty list, so a caller can tell "no
    observation" from "could not look".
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
    entries: list[dict] = []
    for line in raw.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        at = entry.get("at")
        if isinstance(at, bool) or not isinstance(at, (int, float)):
            continue
        if at < since_ms:
            continue
        cost = entry.get("cost")
        if isinstance(cost, bool) or not isinstance(cost, (int, float)) or cost < 0:
            cost = None
        provider = entry.get("provider")
        if not isinstance(provider, str) or not provider.strip():
            provider = None
        if cost is None and provider is None:
            continue
        entries.append({"at": float(at), "cost": cost, "provider": provider})
    return entries


def reported_cost_from_entries(entries) -> Optional[float]:
    """Sum the costs the plugin reported, or None when it reported none."""
    total = 0.0
    found = False
    for entry in entries or ():
        cost = entry.get("cost") if isinstance(entry, dict) else None
        if isinstance(cost, bool) or not isinstance(cost, (int, float)) or cost < 0:
            continue
        total += cost
        found = True
    return total if found else None


def read_reported_cost(client, chat_id: str, since_ms: int = 0) -> Optional[float]:
    """Sum the costs the plugin reported for this chat, or None when there are none.

    The narrow cost-only read, kept for focused verification of the plugin's
    cost lines and for a caller that does not need the per-step providers.
    Closeout itself reads the spool once for both cost and providers, so this
    is not on the production closeout path. A read failure and an empty spool
    both return None so the catalog estimate is kept.
    """
    return reported_cost_from_entries(read_spool_entries(client, chat_id, since_ms))


def _step_start_ms(step: dict) -> Optional[float]:
    """Epoch milliseconds of one step's recorded start, or None."""
    raw = step.get("occurred_at")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        started = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    return started.timestamp() * 1000.0


def _step_span_ms(step: dict) -> float:
    """Full step wall clock for provider attribution.

    Since todo 5102 `duration_ms` is the model phase only, so a provider line
    written late in a long tool step would fall outside it. The tail records
    the full step span as `wall_duration_ms`; older step dicts fall back to
    `duration_ms`.
    """
    for name in ("wall_duration_ms", "duration_ms"):
        duration = step.get(name)
        if isinstance(duration, int) and not isinstance(duration, bool) and duration > 0:
            return float(duration)
    return 0.0


def providers_for_steps(steps, entries) -> list:
    """The serving provider observed for each step, positionally aligned.

    One entry per element of `steps` (None when that step has no observation),
    so the caller can pass it straight to a per-step write. A provider line is
    attributed to the step that was running when it was written: the step with
    the latest start at or before the line's clock, as long as the line falls
    inside that step's own span plus `PROVIDER_MATCH_TOLERANCE_MS`. The line's
    `at` is the node clock and a step start is the worker's clock, so the two
    are compared as near-true time; the tolerance extends only past the step's
    end, so clock skew can miss a line but never moves it to a later step.
    Within one step the last line wins, so a retried request records the
    upstream that finally served it. A line outside every step's span is
    ignored rather than guessed onto a neighbour.
    """
    raw = steps if isinstance(steps, list) else []
    result: list = [None] * len(raw)
    rows = [entry for entry in entries or () if isinstance(entry, dict)
            and isinstance(entry.get("provider"), str)]
    if not rows:
        return result
    windows: list[tuple[float, int, float]] = []
    for index, step in enumerate(raw):
        if not isinstance(step, dict):
            continue
        started = _step_start_ms(step)
        if started is None:
            continue
        windows.append((started, index, started + _step_span_ms(step)
                        + PROVIDER_MATCH_TOLERANCE_MS))
    windows.sort()
    for entry in sorted(rows, key=lambda item: item.get("at") or 0.0):
        at = entry.get("at")
        if isinstance(at, bool) or not isinstance(at, (int, float)):
            continue
        owner = None
        for started, index, end in windows:
            if at < started:
                break
            owner = (index, end)
        if owner is None or at > owner[1]:
            continue
        result[owner[0]] = entry["provider"].strip()
    return result
