"""Per-chat, per-session usage activity (todo 5146).

`chat_model_activity` carries chat/session-level state: request aggregates
recomputed from the ledger (idempotent), plus turn, latest-request and
cumulative counters written by closeout/inline completion. The old message
parsing, watermark, fact-version and backfill paths are retired.
"""

from datetime import datetime, timezone

from storage.repository import chat_model_activity as repo
from storage.repository import model_request_usage as ledger_repo
from storage.service import user as user_service


COUNTER_KEYS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
ACTIVITY_COUNTERS = COUNTER_KEYS


def _public_user_id(user_id: int) -> str | None:
    return user_service.get_live_public_user_id(user_id)


def _as_utc(value) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.astimezone(timezone.utc)
    return parsed.replace(tzinfo=timezone.utc)


def activity_counters(counters: dict | None) -> dict:
    """Normalize worker/ledger counter keys to activity's cache_write naming."""
    counters = counters if isinstance(counters, dict) else {}
    cache_write = counters.get("cache_write_tokens")
    if cache_write is None:
        cache_write = counters.get("cache_creation_tokens")
    return {
        "input_tokens": counters.get("input_tokens"),
        "output_tokens": counters.get("output_tokens"),
        "cache_read_tokens": counters.get("cache_read_tokens"),
        "cache_write_tokens": cache_write,
    }


def prompt_of(counters: dict | None) -> int | None:
    """P = input + cache_write + cache_read, only when all three are known."""
    values = activity_counters(counters)
    parts = [values["input_tokens"], values["cache_write_tokens"], values["cache_read_tokens"]]
    if all(isinstance(value, int) and not isinstance(value, bool) and value >= 0 for value in parts):
        return sum(parts)
    return None


def _latest_prompt(row: dict) -> int | None:
    parts = [
        row.get("latest_input_tokens"),
        row.get("latest_cache_write_tokens"),
        row.get("latest_cache_read_tokens"),
    ]
    if all(isinstance(value, int) and not isinstance(value, bool) and value >= 0 for value in parts):
        return sum(parts)
    return None


def _has_observation(counters: dict) -> bool:
    return any(value is not None for value in counters.values())


def sync_request_aggregates(user_id: int, chat_id: str, session_id: str | None) -> None:
    """Recompute the request-level activity columns from the ledger."""
    public = _public_user_id(user_id)
    if not public:
        return
    session = session_id or ""
    agg = ledger_repo.session_request_aggregates(public, chat_id, session)
    repo.upsert_request_aggregates(user_id, chat_id, session, agg)


def _cumulative_values(counters: dict | None) -> dict:
    mapped = activity_counters(counters)
    return {
        "cumulative_input_tokens": mapped["input_tokens"],
        "cumulative_output_tokens": mapped["output_tokens"],
        "cumulative_cache_read_tokens": mapped["cache_read_tokens"],
        "cumulative_cache_write_tokens": mapped["cache_write_tokens"],
    }


def _latest_values(counters: dict | None) -> dict:
    mapped = activity_counters(counters)
    return {
        "latest_input_tokens": mapped["input_tokens"],
        "latest_output_tokens": mapped["output_tokens"],
        "latest_cache_read_tokens": mapped["cache_read_tokens"],
        "latest_cache_write_tokens": mapped["cache_write_tokens"],
    }


def update_latest_request_id_from_ledger(user_id: int, chat_id: str,
                                         session_id: str | None) -> str | None:
    """Fill claude_code's latest_request_id from the session's latest ledger row."""
    public = _public_user_id(user_id)
    if not public:
        return None
    session = session_id or ""
    request_id = ledger_repo.latest_request_id_for_session(public, chat_id, session)
    if request_id:
        repo.set_latest_request_id(user_id, chat_id, session, request_id)
    return request_id


def record_turn(user_id: int, chat_id: str, session_id: str | None, *,
                turns: int = 0,
                cumulative_total: dict | None = None,
                cumulative_delta: dict | None = None,
                prompts: list[int] | None = None,
                latest: dict | None = None,
                latest_observed_at=None,
                latest_request_id: str | None = None) -> None:
    """Write turn/latest/cumulative columns without touching request aggregates."""
    session = session_id or ""
    total = None
    if cumulative_total is not None:
        mapped = activity_counters(cumulative_total)
        if _has_observation(mapped):
            total = _cumulative_values(cumulative_total)
    delta = None
    if cumulative_delta is not None:
        mapped = activity_counters(cumulative_delta)
        if _has_observation(mapped):
            delta = _cumulative_values(cumulative_delta)
    latest_map = activity_counters(latest) if latest is not None else None
    has_latest = bool(latest_map and _has_observation(latest_map))
    repo.upsert_turn(
        user_id, chat_id, session,
        turns=turns,
        cumulative_total=total,
        cumulative_delta=delta,
        prompts=prompts,
        has_latest=has_latest,
        latest=_latest_values(latest) if has_latest else None,
        latest_observed_at=_as_utc(latest_observed_at),
        latest_request_id=latest_request_id if has_latest else None,
    )


def cumulative_anchor(user_id: int, chat_id: str, session_id: str | None) -> dict | None:
    """The session row's cumulative counters in worker counter naming."""
    row = repo.get_session(user_id, chat_id, session_id or "")
    if row is None:
        return None
    anchor = {
        "input_tokens": row.get("cumulative_input_tokens"),
        "output_tokens": row.get("cumulative_output_tokens"),
        "cache_creation_tokens": row.get("cumulative_cache_write_tokens"),
        "cache_read_tokens": row.get("cumulative_cache_read_tokens"),
    }
    if all(value is None for value in anchor.values()):
        return None
    return anchor


def latest_for_chat(user_id: int, chat_id: str) -> dict | None:
    return repo.latest_for_chat(user_id, chat_id)


def chat_has_usage(user_id: int, chat_id: str) -> bool:
    return repo.chat_has_usage(user_id, chat_id)


def latest_session_for_gate(user_id: int, chat_id: str, session_id: str, session=None):
    return repo.latest_session_for_gate(user_id, chat_id, session_id, session=session)


def _sum_non_null(rows: list[dict], key: str):
    values = [row.get(key) for row in rows if row.get(key) is not None]
    return sum(values) if values else None


def chat_summary(user_id: int, chat_id: str) -> dict | None:
    """Chat-level activity folded across its session rows, or None without rows."""
    rows = repo.get_chat_rows(user_id, chat_id)
    if not rows:
        return None
    ordered = sorted(rows, key=lambda row: (row.get("created_at_unix") or 0, row.get("id") or 0))
    startups = [row["startup_prompt_tokens"] for row in ordered
                if row.get("startup_prompt_tokens") is not None]
    peaks = [row["peak_prompt_tokens"] for row in rows if row.get("peak_prompt_tokens") is not None]
    latest_rows = [row for row in rows if row.get("latest_observed_at") is not None]
    if latest_rows:
        latest_row = max(latest_rows, key=lambda row: (row["latest_observed_at"], row.get("id") or 0))
    else:
        with_latest = [row for row in rows if row.get("latest_input_tokens") is not None
                       or row.get("latest_output_tokens") is not None
                       or row.get("latest_cache_read_tokens") is not None
                       or row.get("latest_cache_write_tokens") is not None]
        latest_row = with_latest[-1] if with_latest else None
    latest_prompt = _latest_prompt(latest_row) if latest_row is not None else None
    cum_input = _sum_non_null(rows, "cumulative_input_tokens")
    cum_cache_read = _sum_non_null(rows, "cumulative_cache_read_tokens")
    cum_cache_write = _sum_non_null(rows, "cumulative_cache_write_tokens")
    cumulative_prompt = (
        cum_input + (cum_cache_write or 0) + (cum_cache_read or 0)
        if cum_input is not None else None
    )
    return {
        "requests": sum(row["requests"] for row in rows),
        "requests_with_prompt": sum(row["requests_with_prompt"] for row in rows),
        "startup_prompt_tokens": startups[0] if startups else None,
        "peak_prompt_tokens": max(peaks) if peaks else None,
        "latest_prompt_tokens": latest_prompt,
        "cumulative_input_tokens": cumulative_prompt,
        "cumulative_cache_read_tokens": cum_cache_read,
        "cache_reuse": (
            cum_cache_read / cumulative_prompt
            if cum_cache_read is not None and cumulative_prompt else None
        ),
    }


def activity_for_chats(user_id: int, chat_ids: list[str]) -> dict[str, dict]:
    """Fold activity rows per chat for trace usage."""
    grouped: dict[str, dict] = {}
    for row in repo.rows_for_chats(user_id, chat_ids):
        entry = grouped.setdefault(row["chat_id"], {
            "turns": 0, "requests": 0, "requests_with_prompt": 0,
            "input_tokens": 0, "output_tokens": 0,
            "cache_read_tokens": 0, "cache_write_tokens": 0,
            "missing_input_tokens": 0, "missing_output_tokens": 0,
            "missing_cache_read_tokens": 0, "missing_cache_write_tokens": 0,
            "duration_ms": 0, "session_ids": set(),
        })
        for name in (
            "turns", "requests", "requests_with_prompt",
            "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens",
            "missing_input_tokens", "missing_output_tokens",
            "missing_cache_read_tokens", "missing_cache_write_tokens", "duration_ms",
        ):
            entry[name] += row[name]
        session_id = row.get("session_id") or ""
        if session_id and row["requests"] > 0:
            entry["session_ids"].add(session_id)
    return grouped
