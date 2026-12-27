"""Read-only OpenRouter Analytics adapter (todos 4570, 5126).

OpenRouter usage windows are rolled up per user from the request ledger
(`model_request_usage`); the account-level analytics aggregate is never written
into `model_usage_window` because the management key sees the whole account,
not one user. This module keeps the two read-only account-level pulls:

- per-session totals filtered to a caller's own chat ids (trace overlay);
- provider-dimension totals for account reconciliation.

Both read with the management key (`OPENROUTER_MANAGEMENT_KEY`) from
`POST /api/v1/analytics/query`. The query body is the documented shape
(`metrics`, `dimensions`, filters, `time_range`, `limit`); the response is
`{"data": {"data": [...], "metadata": ...}}`. Anything malformed degrades to a
bounded error code — never a fabricated zero.
"""

import os
from datetime import date, datetime, timedelta, timezone

import httpx
from loguru import logger

from storage.service import model_usage_window as windows
from storage.util import local_today

OPENROUTER_ANALYTICS_URL = "https://openrouter.ai/api/v1/analytics/query"

# Per-session metrics for the trace usage overlay (todo 4587). A chat's
# OpenRouter requests carry `x-session-id: <chat_id>`, so one
# (session_id, model) row covers that chat's provider-measured traffic.
SESSION_METRICS = [
    "request_count",
    "tokens_prompt",
    "tokens_completion",
    "cached_tokens",
    "cache_write_tokens",
    "uncached_input_tokens",
    "total_usage",
    "avg_latency",
]
SESSION_DIMENSIONS = ["session_id", "model"]
SESSION_MAX_ROWS = 1000
# The provider refuses a session/generation-dimension query wider than 31 days.
MAX_SESSION_DAYS = 31

# The provider rejects `limit` above 10000 with a 400, so this is a hard cap,
# not a safety margin. A window that needs more rows is silently truncated by
# the provider (logged as a warning below) until pagination exists.
MAX_ROWS = 10000
TIMEOUT_SECONDS = 60


def _management_key() -> str:
    return (os.getenv("OPENROUTER_MANAGEMENT_KEY") or "").strip()


def _int(value) -> int:
    try:
        if isinstance(value, bool):
            return 0
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _float(value) -> float | None:
    try:
        if isinstance(value, bool):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _time_range(start: datetime, end: datetime) -> dict:
    return {
        "start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "end": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def _post(client: httpx.Client, key: str, body: dict) -> list[dict]:
    """Run one analytics query and return its row list.

    A malformed envelope raises ValueError so every caller reports one bounded
    failure code instead of touching a shape it did not expect.
    """
    resp = client.post(
        OPENROUTER_ANALYTICS_URL,
        json=body,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        timeout=TIMEOUT_SECONDS,
    )
    resp.raise_for_status()
    payload = resp.json()
    data = payload.get("data") if isinstance(payload, dict) else None
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError("analytics payload has no data.data list")
    metadata = data.get("metadata") if isinstance(data, dict) else None
    if isinstance(metadata, dict) and metadata.get("truncated"):
        logger.warning(
            "openrouter analytics: query truncated at {} rows; window undercounted",
            metadata.get("row_count"),
        )
    return rows


def _session_totals() -> dict:
    return {
        "requests": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_creation_tokens": 0,
        "cost_usd": 0.0,
    }


# Provider-dimension reconciliation (todo 4758). Read-only: the ledger's own
# `provider` column is the stored observation; this pull only says what the
# provider itself attributed for the same window, so a caller can compare the
# two without a second writer or a new window row.
PROVIDER_DIMENSION_METRICS = [
    "request_count",
    "tokens_prompt",
    "cached_tokens",
    "cache_write_tokens",
    "uncached_input_tokens",
]


def _provider_query(client: httpx.Client, key: str, start: datetime, end: datetime) -> list[dict]:
    body = {
        "metrics": PROVIDER_DIMENSION_METRICS,
        "dimensions": ["provider"],
        "granularity": windows.GRAIN_HOUR,
        "time_range": _time_range(start, end),
        "limit": MAX_ROWS,
    }
    return _post(client, key, body)


def fold_provider_rows(rows: list[dict]) -> list[dict]:
    """Sum provider-dimension rows per provider over the queried window.

    Field map is the same one the model fold uses: `uncached_input_tokens` is
    the provider's own uncached split (falling back to prompt - cached), and
    the share denominator is uncached + cached + cache write, so both sides of
    the reconciliation compute one metric.
    """
    totals: dict[str, dict] = {}
    for item in rows:
        if not isinstance(item, dict):
            continue
        provider = item.get("provider")
        if not isinstance(provider, str) or not provider.strip():
            continue
        name = provider.strip()
        bucket = totals.setdefault(name, {
            "requests": 0, "input_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0,
        })
        prompt = _int(item.get("tokens_prompt"))
        cached = _int(item.get("cached_tokens"))
        uncached = item.get("uncached_input_tokens")
        input_tokens = _int(uncached) if uncached is not None else max(0, prompt - cached)
        bucket["requests"] += _int(item.get("request_count"))
        bucket["input_tokens"] += input_tokens
        bucket["cache_read_tokens"] += cached
        bucket["cache_write_tokens"] += _int(item.get("cache_write_tokens"))
    out = []
    for name, total in sorted(totals.items()):
        prompt = total["input_tokens"] + total["cache_read_tokens"] + total["cache_write_tokens"]
        out.append({
            "provider": name,
            **total,
            "prompt_tokens": prompt,
            "cache_share": round(total["cache_read_tokens"] / prompt, 4) if prompt > 0 else None,
        })
    return out


def provider_dimension_totals(days: int = 1, day: str | None = None,
                              *, client: httpx.Client | None = None) -> dict:
    """One read-only provider-dimension pull for a local day or a day span.

    `day` (`YYYY-MM-DD`) narrows the window to one local day, else the last
    `days` local days including today. Hour granularity is pulled and folded
    locally because the provider's own day bucket is UTC, which would
    misattribute a local day. Nothing is written; a missing key or a
    transport/parse failure returns a bounded status with no rows.
    """
    key = _management_key()
    if not key:
        return {"status": "unavailable", "reason": "no_management_key",
                "window": day or f"{days}d", "rows": []}
    if day:
        local_date = date.fromisoformat(day)
        first = local_date
        span = 1
    else:
        span = max(1, int(days))
        last = local_today()
        first = last - timedelta(days=span - 1)
    start = windows.day_start_utc(first)
    end = windows.day_start_utc(first + timedelta(days=span))

    owns_client = client is None
    client = client or httpx.Client()
    try:
        rows = _provider_query(client, key, start, end)
    except Exception as exc:  # noqa: BLE001 - surfaces as a bounded code, never a raise
        logger.warning("openrouter provider dimensions pull failed: {}", type(exc).__name__)
        reason = "transport_error" if isinstance(exc, (httpx.HTTPError, OSError)) else "bad_payload"
        return {"status": "error", "reason": reason, "window": day or f"{days}d", "rows": []}
    finally:
        if owns_client:
            client.close()
    folded = fold_provider_rows(rows)
    total = {
        "requests": sum(row["requests"] for row in folded),
        "input_tokens": sum(row["input_tokens"] for row in folded),
        "cache_read_tokens": sum(row["cache_read_tokens"] for row in folded),
        "cache_write_tokens": sum(row["cache_write_tokens"] for row in folded),
    }
    prompt = total["input_tokens"] + total["cache_read_tokens"] + total["cache_write_tokens"]
    return {
        "status": "ok",
        "window": {"start": start.isoformat(), "end": end.isoformat(),
                   "label": day or f"{first.isoformat()}..{(first + timedelta(days=span - 1)).isoformat()}"},
        "rows": folded,
        "totals": {**total, "prompt_tokens": prompt,
                   "cache_share": round(total["cache_read_tokens"] / prompt, 4) if prompt > 0 else None},
    }


def fold_session_rows(rows: list[dict]) -> dict[str, dict]:
    """Sum provider rows per session id, mapping the provider's metric names.

    Chat keys are the caller's own chat ids, so the overlay never has to guess
    which trace a session belongs to. Field map (todo 4587 probe):
    `uncached_input_tokens` -> input (falling back to prompt - cached),
    `tokens_completion` -> output, `cached_tokens` -> cache read,
    `cache_write_tokens` -> cache creation, `total_usage` -> real USD.
    """
    totals: dict[str, dict] = {}
    for item in rows:
        if not isinstance(item, dict):
            continue
        chat_id = item.get("session_id")
        if not isinstance(chat_id, str) or not chat_id:
            continue
        entry = totals.setdefault(chat_id, _session_totals())
        prompt = _int(item.get("tokens_prompt"))
        cached = _int(item.get("cached_tokens"))
        uncached = item.get("uncached_input_tokens")
        entry["input_tokens"] += _int(uncached) if uncached is not None else max(0, prompt - cached)
        entry["output_tokens"] += _int(item.get("tokens_completion"))
        entry["cache_read_tokens"] += cached
        entry["cache_creation_tokens"] += _int(item.get("cache_write_tokens"))
        entry["requests"] += _int(item.get("request_count"))
        entry["cost_usd"] += _float(item.get("total_usage")) or 0.0
    for entry in totals.values():
        entry["cost_usd"] = round(entry["cost_usd"], 10)
    return totals


def openrouter_session_totals(chat_ids, start: datetime, end: datetime,
                              *, client: httpx.Client | None = None) -> dict:
    """Provider session aggregates for these chats (todo 4587).

    Returns `{"status": "ok", "chats": {chat_id: totals}}`, or a bounded
    failure (`unavailable` / `error` with a `reason`) that the trace usage read
    fails open on. This never raises: a read path must not break because the
    provider is down, the key is missing, or the window is out of range.
    """
    ids = [chat_id for chat_id in (chat_ids or []) if isinstance(chat_id, str) and chat_id]
    if not ids:
        return {"status": "unavailable", "reason": "no_chats", "chats": {}}
    key = _management_key()
    if not key:
        return {"status": "unavailable", "reason": "no_management_key", "chats": {}}
    if not isinstance(start, datetime) or not isinstance(end, datetime):
        return {"status": "unavailable", "reason": "invalid_window", "chats": {}}
    start = start.astimezone(timezone.utc)
    end = end.astimezone(timezone.utc)
    if end <= start:
        return {"status": "unavailable", "reason": "invalid_window", "chats": {}}
    if end - start > timedelta(days=MAX_SESSION_DAYS):
        return {"status": "unavailable", "reason": "window_too_old", "chats": {}}
    body = {
        "metrics": SESSION_METRICS,
        "dimensions": SESSION_DIMENSIONS,
        "filters": [{"field": "session_id", "operator": "in", "value": ids}],
        "time_range": _time_range(start, end),
        "limit": SESSION_MAX_ROWS,
    }
    owns_client = client is None
    client = client or httpx.Client()
    try:
        rows = _post(client, key, body)
    except Exception as exc:
        logger.warning("openrouter session analytics pull failed: {}", type(exc).__name__)
        reason = "transport_error" if isinstance(exc, (httpx.HTTPError, OSError)) else "bad_payload"
        return {"status": "error", "reason": reason, "chats": {}}
    finally:
        if owns_client:
            client.close()
    return {"status": "ok", "chats": fold_session_rows(rows)}
