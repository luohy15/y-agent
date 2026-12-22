"""Per-request transcript usage: validation, attribution, ingest record, read.

Rows arrive from a scanner that already decided which of the owner's chats a
request belongs to. This service checks that claim again, stores the counters,
and reads them back per trace. It does not infer anything the transcript did
not record: cost is unavailable, and historical completeness is unknown.
"""

import re
from datetime import datetime, timedelta, timezone

from storage.repository import chat_request_usage as repo
from storage.service import user_preference as user_pref_service


INGEST_KEY = "chat_request_usage_ingest"

COUNTERS = repo.COUNTERS
MAX_ROWS = 500
MAX_BYTES = 512 * 1024
MAX_COUNTER = 10_000_000
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,200}$")
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
CHAT_ID_RE = re.compile(r"^[0-9a-z-]{1,64}$")
TRACE_ID_RE = re.compile(r"^[^\s\]]{1,200}$")
MAX_HINTS = 200
RUN_FUTURE = timedelta(minutes=10)
REQUESTED_AT_PAST = timedelta(days=400)
REQUESTED_AT_FUTURE = timedelta(minutes=10)

RUN_COUNT_FIELDS = (
    "files_seen",
    "files_uploaded",
    "files_unmatched",
    "files_in_progress",
    "files_failed",
    "malformed_lines",
    "rows_sent",
    "rows_rejected",
    "unattributed_requests",
    "unsupported_subagent_requests",
)
# files_unmatched is expected: personal interactive sessions never match.
# Everything else besides the two plain volume counts is an exception.
CLEAN_IGNORED = {"files_seen", "files_uploaded", "rows_sent", "files_unmatched"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _reason(row_index: int, reason: str) -> dict:
    return {"index": row_index, "reason": reason}


def _printable(value: str) -> bool:
    return all(ch.isprintable() and ch not in "\r\n\t" for ch in value)


def _counter(value):
    """Return the integer, or None when the value is not a legal counter.

    A bool is an int in Python and is rejected on purpose. So is anything that
    is not a finite integer inside the closed range.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0 or value > MAX_COUNTER:
        return None
    return value


def _requested_at(value: str, now: datetime):
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    if not (now - REQUESTED_AT_PAST <= parsed <= now + REQUESTED_AT_FUTURE):
        return None
    return parsed.astimezone(timezone.utc).isoformat()


def _trace_id_ok(value) -> bool:
    return isinstance(value, str) and bool(TRACE_ID_RE.fullmatch(value)) and _printable(value)


def validate_sessions(sessions) -> list[dict]:
    """Check a resolve payload's shape. Raises ValueError naming the bad field.

    Everything that reaches the database lookup is a bounded string of the
    same character set the upload accepts, so a malformed nested value is a
    422, not an exception deep inside the query.
    """
    if not isinstance(sessions, list):
        raise ValueError("sessions must be a list")
    clean = []
    for index, session in enumerate(sessions):
        if not isinstance(session, dict):
            raise ValueError(f"sessions[{index}] must be an object")
        session_id = session.get("session_id")
        if not isinstance(session_id, str) or not SESSION_ID_RE.fullmatch(session_id):
            raise ValueError(f"sessions[{index}].session_id")
        hints = session.get("hints")
        if hints is None:
            hints = []
        if not isinstance(hints, list) or len(hints) > MAX_HINTS:
            raise ValueError(f"sessions[{index}].hints")
        clean_hints = []
        for position, hint in enumerate(hints):
            where = f"sessions[{index}].hints[{position}]"
            if not isinstance(hint, dict):
                raise ValueError(f"{where} must be an object")
            chat_id = hint.get("chat_id")
            if not isinstance(chat_id, str) or not CHAT_ID_RE.fullmatch(chat_id):
                raise ValueError(f"{where}.chat_id")
            trace_id = hint.get("trace_id")
            if trace_id is not None and not _trace_id_ok(trace_id):
                raise ValueError(f"{where}.trace_id")
            clean_hints.append({"chat_id": chat_id, "trace_id": trace_id})
        clean.append({"session_id": session_id, "hints": clean_hints})
    return clean


_APPLIED_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
# A per-request duration is derived locally from the CLI's own request marker.
# Its derivation rule lives in the PRD; no provenance column is stored.
MAX_DURATION_MS = 600_000


def _applied_effort(value):
    """A known level, or None when the transcript omitted or garbled it."""
    if not isinstance(value, str):
        return None
    normalized = value.lower()
    if normalized not in _APPLIED_EFFORTS:
        return None
    return normalized


def _duration_ms(value):
    """A bounded local duration in integer milliseconds, or None."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value <= 0 or value > MAX_DURATION_MS:
        return None
    return value


def validate_row(row: dict, index: int, now: datetime | None = None):
    """Check one uploaded row. Returns (clean_row, None) or (None, rejection)."""
    now = now or _now()
    if not isinstance(row, dict):
        return None, _reason(index, "not_an_object")

    request_id = row.get("request_id")
    if not isinstance(request_id, str) or not REQUEST_ID_RE.fullmatch(request_id):
        return None, _reason(index, "request_id")
    session_id = row.get("session_id")
    if not isinstance(session_id, str) or not SESSION_ID_RE.fullmatch(session_id):
        return None, _reason(index, "session_id")
    chat_id = row.get("chat_id")
    if not isinstance(chat_id, str) or not CHAT_ID_RE.fullmatch(chat_id):
        return None, _reason(index, "chat_id")
    model = row.get("model")
    if not isinstance(model, str) or not model or len(model) > 200 or not _printable(model):
        return None, _reason(index, "model")
    requested_at = _requested_at(row.get("requested_at"), now)
    if requested_at is None:
        return None, _reason(index, "requested_at")
    attribution = row.get("attribution")
    if attribution not in ("hint", "session"):
        return None, _reason(index, "attribution")
    trace_id = row.get("trace_id")
    if attribution == "hint" and not (trace_id is None or _trace_id_ok(trace_id)):
        return None, _reason(index, "trace_id")

    duration_ms = row.get("duration_ms")
    if duration_ms is not None:
        duration_ms = _duration_ms(duration_ms)
        if duration_ms is None:
            return None, _reason(index, "duration_ms")

    usage = row.get("usage")
    clean = {
        "request_id": request_id,
        "session_id": session_id,
        "chat_id": chat_id,
        "model": model,
        "requested_at": requested_at,
        "attribution": attribution,
        "trace_id": trace_id if attribution == "hint" else None,
        "applied_effort": _applied_effort(row.get("applied_effort")),
        "duration_ms": duration_ms,
        # Only the Claude Code transcript scanner uploads here, so the backend
        # is stamped server-side rather than trusted from the payload.
        "backend": "claude_code",
    }
    if not isinstance(usage, dict) or not any(name in usage for name in COUNTERS):
        clean["usage_state"] = "missing"
        for name in COUNTERS:
            clean[name] = None
        return clean, None

    for name in COUNTERS:
        if name not in usage or usage[name] is None:
            clean[name] = None
            continue
        value = _counter(usage[name])
        if value is None:
            return None, _reason(index, name)
        clean[name] = value
    clean["usage_state"] = "observed"
    return clean, None


def validate_rows(rows: list, now: datetime | None = None) -> dict:
    """Split a batch into accepted rows and per-row rejections.

    One bad row does not reject its neighbours. The size limits are the
    caller's to enforce before this runs.
    """
    accepted = []
    rejected = []
    for index, row in enumerate(rows):
        clean, rejection = validate_row(row, index, now)
        if rejection is not None:
            rejected.append(rejection)
        else:
            clean["index"] = index
            accepted.append(clean)
    return {"accepted": accepted, "rejected": rejected}


def _chat_lookup(user_id: int, chat_ids: list[str]) -> dict[str, dict]:
    """Owner chats keyed by public chat id, with the fields attribution needs."""
    from storage.database.base import get_db
    from storage.entity.chat import ChatEntity

    if not chat_ids:
        return {}
    with get_db() as session:
        found = session.query(ChatEntity).filter(
            ChatEntity.user_id == user_id,
            ChatEntity.chat_id.in_(chat_ids),
        ).all()
    return {
        row.chat_id: {
            "backend": row.backend or "",
            "trace_id": row.trace_id or "",
            "routine_id": row.routine_id or "",
            "external_id": row.external_id or "",
        }
        for row in found
    }


def _hint_chat(chat: dict | None, hint: dict) -> str | None:
    """Why a hint does not identify this owner's chat, or None when it does."""
    if chat is None:
        return "not_owner_chat"
    if chat["backend"] != "claude_code":
        return "backend_not_claude_code"
    # A routine hint carries no trace. It is valid for the owner's claude_code
    # chat that belongs to a routine, whether or not that chat also has a trace.
    if hint.get("trace_id") is None:
        return None if chat["routine_id"] else "routine_required"
    if chat["trace_id"] != hint["trace_id"]:
        return "trace_mismatch"
    return None


def resolve_sessions(user_id: int, sessions: list[dict]) -> dict:
    """Validate attribution hints and resolve the session-level chat.

    A hint counts only for the owner's own claude_code chat whose trace matches
    the hint. A routine hint (trace_id null) additionally needs a chat that
    belongs to a routine. The session-level chat is the owner's chat whose
    external_id is the session id, when there is one. Nothing here writes.
    Raises ValueError for a payload validate_sessions refuses.
    """
    sessions = validate_sessions(sessions)
    chat_ids = []
    for session in sessions:
        for hint in session.get("hints") or []:
            chat_id = hint.get("chat_id")
            if isinstance(chat_id, str):
                chat_ids.append(chat_id)
    chats = _chat_lookup(user_id, chat_ids)
    external = _external_sessions(user_id, [s.get("session_id") for s in sessions])

    resolved = []
    for session in sessions:
        hints = []
        for hint in session.get("hints") or []:
            chat_id = hint.get("chat_id")
            reason = _hint_chat(chats.get(chat_id), hint)
            hints.append({
                "chat_id": chat_id,
                "trace_id": hint.get("trace_id"),
                "valid": reason is None,
                "reason": reason,
            })
        session_id = session.get("session_id")
        resolved.append({
            "session_id": session_id,
            "session_chat_id": external.get(session_id),
            "hints": hints,
        })
    return {"sessions": resolved}


def _external_sessions(user_id: int, session_ids: list) -> dict[str, str]:
    """Map a session id to the owner's claude_code chat whose external_id
    equals it. Upload accepts no other backend, so resolve offers none."""
    from storage.database.base import get_db
    from storage.entity.chat import ChatEntity

    wanted = [s for s in session_ids if isinstance(s, str) and s]
    if not wanted:
        return {}
    with get_db() as session:
        rows = session.query(ChatEntity.external_id, ChatEntity.chat_id).filter(
            ChatEntity.user_id == user_id,
            ChatEntity.backend == "claude_code",
            ChatEntity.external_id.in_(wanted),
        ).all()
    return {row.external_id: row.chat_id for row in rows}


def _row_accepted(chat: dict | None, row: dict) -> bool:
    """Whether this row's attribution is one resolve would have validated.

    A row says how it was attributed, and that claim is checked the same way as
    a hint. `session` requires the owner's claude_code chat whose external id is
    this session. `hint` requires the same chat, trace and routine facts a hint
    needs. Merely belonging to some trace is not enough, and a chat whose
    external id has since changed still accepts the hint it was resolved under.
    """
    if chat is None or chat["backend"] != "claude_code":
        return False
    if row.get("attribution") == "session":
        return bool(chat["external_id"]) and chat["external_id"] == row["session_id"]
    if row.get("attribution") == "hint":
        return _hint_chat(chat, {"chat_id": row["chat_id"], "trace_id": row.get("trace_id")}) is None
    return False


def store_rows(user_id: int, rows: list[dict]) -> dict:
    """Validate, drop rows whose attribution does not check out, upsert the rest."""
    checked = validate_rows(rows)
    chats = _chat_lookup(user_id, [row["chat_id"] for row in checked["accepted"]])
    kept = []
    for row in checked["accepted"]:
        if _row_accepted(chats.get(row["chat_id"]), row):
            kept.append(row)
        else:
            checked["rejected"].append(_reason(row["index"], "chat_not_resolved"))
    from storage.service import model_pricing
    from storage.service import model_request_usage as ledger

    # One catalog lookup and one model_pricing read per upload, reused for the
    # stored rows and the ledger.
    aliases = ledger.used_aliases()
    overrides = model_pricing.load_overrides(user_id)
    provider_aliases = overrides["aliases"]
    provider_prices = overrides["provider_prices"]
    for row in kept:
        # Attribution was checked above. It is not a column.
        for key in ("index", "attribution", "trace_id"):
            row.pop(key, None)
        row["model"] = model_pricing.canonical_usage_model(
            row["model"], aliases, provider_aliases, at=row.get("requested_at"))
    stored = repo.upsert_rows(user_id, kept)
    # Write-through the durable request ledger (todo 4570). A ledger failure is
    # logged inside the service and never fails the upload.
    ledger.record_transcript_rows(
        user_id, kept, aliases=aliases,
        provider_aliases=provider_aliases, provider_prices=provider_prices,
        flat_subscriptions=overrides["flat_subscriptions"])
    return {
        "accepted": stored["accepted"],
        "rejected": checked["rejected"],
        "conflicts": stored["conflicts"],
    }


def turn_delta(current: dict, previous: dict | None) -> tuple[dict, str]:
    """Per-turn counters from two thread totals.

    No previous row passes the current counters through (`first`). A NULL on
    either side of one counter stays NULL. If any present counter moves
    backwards, the whole turn resets to the current counters (`regression`).
    """
    counters = {name: current.get(name) for name in COUNTERS}
    if previous is None:
        return counters, "first"
    deltas = {}
    for name in COUNTERS:
        cur = current.get(name)
        prev = previous.get(name)
        if cur is None or prev is None:
            deltas[name] = None
            continue
        if prev > cur:
            return counters, "regression"
        deltas[name] = cur - prev
    return deltas, "delta"


def previous_anchor(user_id: int, chat_id: str, session_id: str, exclude_request_id: str):
    """Anchor counters for the latest other row of this thread.

    A cumulative column wins when it is present. A legacy row (cumulative NULL)
    anchors with the stored counter. No row means this is the first turn.
    """
    row = repo.latest_usage_row(user_id, chat_id, session_id, exclude_request_id)
    if row is None:
        return None
    return {
        name: row.get(name) if row.get(f"cumulative_{name}") is None else row[f"cumulative_{name}"]
        for name in COUNTERS
    }


def record_backend_turn(user_id: int, chat_id: str, session_id: str, model: str,
                        requested_at: str, request_id: str, usage: dict,
                        cumulative=None, backend=None, ledger: bool = True,
                        duration_ms: int | None = None) -> dict:
    """Persist trusted worker turn usage, not a transcript-upload attribution.

    The worker supplies the owned chat and normalized counters. Uploads keep
    their separate Claude-only attribution checks. `cumulative`, when given, is
    this turn's thread total and is stored beside the delta counters. `backend`
    names the agent backend (`codex` / `agy` / `dsh` / `pi`) for the non-Claude usage
    source. `ledger=False` suppresses the turn-level request-ledger row when the
    caller writes its own per-step rows (dsh), so one turn is never counted
    twice. `duration_ms`, when given, is the turn's wall-clock span and is
    written to the request ledger only; the chat request usage row keeps its
    transcript-derived bounded duration. `model` is canonicalized with the
    owner aliases before storage, the same way `store_rows` and the request
    ledger record it.
    """
    from storage.service import model_pricing
    from storage.service import model_request_usage as ledger_service

    aliases = ledger_service.used_aliases()
    provider_aliases = model_pricing.load_overrides(user_id)["aliases"]
    model = model_pricing.canonical_usage_model(
        model, aliases, provider_aliases, at=requested_at)
    counters = {name: usage.get(name) for name in COUNTERS}
    state = usage.get("usage_state")
    if state not in ("observed", "missing"):
        state = "observed" if any(value is not None for value in counters.values()) else "missing"
    row = {
        "chat_id": chat_id,
        "session_id": session_id,
        "model": model,
        "requested_at": requested_at,
        "request_id": request_id,
        "usage_state": state,
        "backend": backend,
        **counters,
    }
    if cumulative is not None:
        row.update({f"cumulative_{name}": cumulative.get(name) for name in COUNTERS})
    outcome = repo.upsert_rows(user_id, [row])
    # Write-through the durable request ledger (todo 4570). Only codex / agy /
    # pi use the turn-level row; dsh passes ledger=False and writes one row per
    # step instead. A ledger failure is logged inside the service and never
    # fails the turn.
    if ledger:
        ledger_service.record_turn(
            user_id, chat_id, backend or "", model, requested_at, request_id, counters,
            duration_ms=duration_ms,
        )
    return outcome


def _nonneg_int(value, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(field)
    return value


def _run_time(value, field: str) -> datetime:
    """A timezone-aware ISO timestamp, normalized to UTC. Anything else is refused,
    so a stored run can always be compared with the current time."""
    if not isinstance(value, str) or not value or len(value) > 64:
        raise ValueError(field)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(field) from exc
    if parsed.tzinfo is None:
        raise ValueError(field)
    return parsed.astimezone(timezone.utc)


def _parse_aware(value) -> datetime | None:
    """A stored timestamp, or None when it is missing, malformed or naive."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def record_run(user_id: int, run: dict) -> dict:
    """Store one scanner run as this user's latest run for its host.

    Outcome is `clean` only when every exception counter is zero.
    files_unmatched does not spoil a run: personal sessions are expected to
    stay unmatched. The record keeps the counts either way.
    """
    host = run.get("host")
    if not isinstance(host, str) or not host or len(host) > 200:
        raise ValueError("host")
    counts = {field: _nonneg_int(run.get(field, 0), field) for field in RUN_COUNT_FIELDS}
    conflicts = run.get("conflicts") or {}
    if not isinstance(conflicts, dict):
        raise ValueError("conflicts")
    unknown = set(conflicts) - {"session", "chat", "model"}
    if unknown:
        raise ValueError(f"conflicts.{sorted(unknown)[0]}")
    started_at = _run_time(run.get("started_at"), "started_at")
    finished_at = _run_time(run.get("finished_at"), "finished_at")
    if started_at > finished_at:
        raise ValueError("started_at after finished_at")
    if finished_at > _now() + RUN_FUTURE:
        raise ValueError("finished_at in the future")
    counts["conflicts"] = {
        "session": _nonneg_int(conflicts.get("session", 0), "conflicts.session"),
        "chat": _nonneg_int(conflicts.get("chat", 0), "conflicts.chat"),
        "model": _nonneg_int(conflicts.get("model", 0), "conflicts.model"),
    }
    spoiled = [
        field for field in RUN_COUNT_FIELDS
        if field not in CLEAN_IGNORED and counts[field]
    ]
    if any(counts["conflicts"].values()):
        spoiled.append("conflicts")
    counts["outcome"] = "clean" if not spoiled else "completed_with_exceptions"
    counts["started_at"] = started_at.isoformat()
    counts["finished_at"] = finished_at.isoformat()

    current = user_pref_service.get_preference(user_id, INGEST_KEY)
    stored = dict(current.value) if current is not None and isinstance(current.value, dict) else {}
    latest = dict(stored.get("latest_run") or {})
    latest[host] = counts
    stored["latest_run"] = latest
    user_pref_service.upsert_preference(user_id, INGEST_KEY, stored)
    return counts


def latest_run(user_id: int) -> dict | None:
    """The most recently finished run across hosts, or None when none exists."""
    current = user_pref_service.get_preference(user_id, INGEST_KEY)
    if current is None or not isinstance(current.value, dict):
        return None
    runs = [run for run in (current.value.get("latest_run") or {}).values() if isinstance(run, dict)]
    # A record without a usable timezone-aware finish time cannot be ordered
    # against the others, so it is ignored rather than allowed to raise.
    finished = [(when, run) for run in runs if (when := _parse_aware(run.get("finished_at")))]
    if not finished:
        return None
    return max(finished, key=lambda pair: pair[0])[1]


def _sum(rows: list, counter: str) -> tuple[int, int]:
    """(sum of present values, count of rows whose value is NULL)."""
    present = [getattr(row, counter) for row in rows if getattr(row, counter) is not None]
    return sum(present), len(rows) - len(present)


def _counter_block(rows: list) -> dict:
    """Counters over these requests, plus their derived total duration.

    `duration_ms` is a locally derived per-request value (todo 4577); the block
    sums it over the rows that have one. It is a payload value, never a stored
    rollup column.
    """
    timed = [row for row in rows if row.duration_ms is not None]
    block = {
        "requests_observed": len(rows),
        "missing_requests": {},
        "duration_ms": sum(row.duration_ms for row in timed),
    }
    for counter in COUNTERS:
        total, missing = _sum(rows, counter)
        block[counter] = total
        block["missing_requests"][counter] = missing
    return block


def _inbound(json_content: str) -> int:
    """User-role messages in a chat body. A body that does not parse counts 0."""
    import json

    try:
        payload = json.loads(json_content or "")
    except (ValueError, TypeError):
        return 0
    messages = payload.get("messages") if isinstance(payload, dict) else None
    if not isinstance(messages, list):
        return 0
    return sum(1 for message in messages if isinstance(message, dict) and message.get("role") == "user")


def _provider_totals(chat_ids: list[str], chats: list, now: datetime) -> dict:
    """One OpenRouter session query for every chat on the trace (todo 4587).

    The provider's session dimension is bounded to 31 days, checked inside the
    analytics service; this only builds the trace window and fails open.
    """
    if not chat_ids:
        return {"status": "unavailable", "reason": "no_chats", "chats": {}}
    try:
        from storage.service import model_usage_analytics

        # `created_at_unix` is milliseconds; `fromtimestamp` takes seconds.
        # The whole window build is inside the guard so a malformed stored
        # value can only degrade the overlay, never fail the read.
        starts = [chat.created_at_unix for chat in chats if chat.created_at_unix]
        start = (
            datetime.fromtimestamp(min(starts) / 1000, tz=timezone.utc) - timedelta(minutes=5)
            if starts else now - timedelta(minutes=5)
        )
        return model_usage_analytics.openrouter_session_totals(chat_ids, start, now)
    except Exception:
        return {"status": "unavailable", "reason": "unexpected_error", "chats": {}}


def _provider_overlay(per_chat: list[dict], provider: dict) -> tuple[dict, dict]:
    """Per-chat provider blocks and the trace cost envelope (todo 4587).

    Pure: no database or network, so the fixture checks can drive it directly.
    A chat OpenRouter saw gets its own block with the provider counters, real
    USD cost and a transcript-coverage pair; the envelope aggregates those
    chats and names whether the trace is fully, partially or not covered.
    """
    totals = provider.get("chats") if provider.get("status") == "ok" else None
    totals = totals if isinstance(totals, dict) else {}
    transcript_requests = sum(entry.get("requests_observed", 0) for entry in per_chat)
    blocks: dict[str, dict] = {}
    covered: list[str] = []
    cost = 0.0
    for entry in per_chat:
        chat_id = entry.get("chat_id")
        totals_row = totals.get(chat_id) if isinstance(chat_id, str) else None
        if not isinstance(totals_row, dict):
            continue
        requests = totals_row.get("requests", 0)
        blocks[chat_id] = {
            "requests": requests,
            "input_tokens": totals_row.get("input_tokens", 0),
            "output_tokens": totals_row.get("output_tokens", 0),
            "cache_creation_tokens": totals_row.get("cache_creation_tokens", 0),
            "cache_read_tokens": totals_row.get("cache_read_tokens", 0),
            "cost_usd": totals_row.get("cost_usd", 0.0),
            "coverage": {
                "transcript_requests": entry.get("requests_observed", 0),
                "provider_requests": requests,
            },
        }
        covered.append(chat_id)
        cost += totals_row.get("cost_usd") or 0.0

    coverage = {
        "covered_chats": len(covered),
        "total_chats": len(per_chat),
        "provider_requests": sum(blocks[chat_id]["requests"] for chat_id in covered),
        "transcript_requests": transcript_requests,
    }
    if not covered:
        return {}, {
            "status": "unavailable",
            "reason": provider.get("reason") or "no_provider_rows",
            "cost_usd": None,
            "covered_chat_ids": [],
            "coverage": coverage,
        }
    return blocks, {
        "status": "provider" if len(covered) == len(per_chat) else "partial",
        "cost_usd": round(cost, 10),
        "covered_chat_ids": covered,
        "coverage": coverage,
    }


def aggregate_for_trace(user_id: int, trace_id: str, now: datetime | None = None) -> dict:
    """Totals, per model and per chat for one trace, plus scan freshness.

    `sessions` counts chats associated with the trace. `transcripts` counts distinct session
    ids in the uploaded rows. `turns` comes from the derived activity table and
    `inbound` from the chat body. Claude Code requests stay uploaded-record
    counts; an agy Request is one attributed assistant message from the
    activity table (`usage_granularity='assistant_message'`, todo 4483). Other
    non-Claude chats with worker usage rows are collected at turn granularity;
    those without rows remain uncollected. The `tokens` block keeps its
    uploaded-row observations for its missing-counter counts. `cost` overlays
    OpenRouter's provider-measured session cost at read time (todo 4587): a
    chat it saw also gets a `provider` block with real USD and transcript
    coverage; anything unavailable fails open to the transcript-only report.
    """
    from storage.database.base import get_db
    from storage.entity.chat import ChatEntity

    now = now or _now()
    with get_db() as session:
        chats = session.query(ChatEntity).filter(
            ChatEntity.user_id == user_id,
            ChatEntity.trace_id == trace_id,
        ).order_by(ChatEntity.created_at_unix.asc()).all()

    chat_ids = [chat.chat_id for chat in chats]
    backend_by_chat = {chat.chat_id: chat.backend or "" for chat in chats}
    agy_chat_ids = [chat.chat_id for chat in chats if (chat.backend or "") == "agy"]
    rows = repo.rows_for_chats(user_id, chat_ids)
    activity = repo.activity_for_chats(user_id, chat_ids)
    agy_activity_by_model = repo.activity_by_model(user_id, agy_chat_ids)
    by_chat: dict[str, list] = {}
    for row in rows:
        by_chat.setdefault(row.chat_id, []).append(row)

    per_chat = []
    total_requests = 0
    for chat in chats:
        backend = chat.backend or ""
        counts = activity.get(chat.chat_id, {"turns": 0, "requests": 0})
        entry = {
            "chat_id": chat.chat_id,
            "skill": chat.skill or "",
            "bot_name": chat.bot_name or "",
            "tier": chat.tier or "",
            "backend": backend,
            "created_at_unix": chat.created_at_unix or 0,
            "turns": counts["turns"],
            "inbound": _inbound(chat.json_content),
        }
        chat_rows = by_chat.get(chat.chat_id, [])
        if backend == "agy":
            entry["collected"] = True
            entry["usage_granularity"] = "assistant_message"
            entry.update(_counter_block(chat_rows))
            entry["requests_observed"] = counts["requests"]
        elif backend == "claude_code":
            entry["collected"] = True
            entry["usage_granularity"] = "request"
            entry.update(_counter_block(chat_rows))
        elif not chat_rows:
            entry["collected"] = False
            entry["reason"] = "backend_not_claude_code"
            entry["requests_observed"] = 0
        else:
            entry["collected"] = True
            entry["usage_granularity"] = "turn"
            entry.update(_counter_block(chat_rows))
        total_requests += entry["requests_observed"]
        per_chat.append(entry)

    by_model: dict[str, list] = {}
    for row in rows:
        by_model.setdefault(row.model, []).append(row)
    per_model = []
    for model in sorted(set(by_model) | set(agy_activity_by_model)):
        model_rows = by_model.get(model, [])
        block = _counter_block(model_rows)
        # Row counts are the request count only for non-agy backends; an agy
        # chat is counted by its attributed assistant messages, so its launch
        # rows never add a request (todo 4483).
        non_agy_rows = [
            row for row in model_rows if backend_by_chat.get(row.chat_id) != "agy"
        ]
        block["requests_observed"] = (
            len(non_agy_rows) + agy_activity_by_model.get(model, {}).get("requests", 0)
        )
        per_model.append({"model": model, **block})

    provider = _provider_totals(chat_ids, chats, now)
    provider_chats, cost = _provider_overlay(per_chat, provider)
    for entry in per_chat:
        block = provider_chats.get(entry["chat_id"])
        if block is not None:
            entry["provider"] = block

    return {
        "trace_id": trace_id,
        "sessions": len(chats),
        "transcripts": len({row.session_id for row in rows}),
        "requests": total_requests,
        "turns": sum(entry["turns"] for entry in per_chat),
        "inbound": sum(entry["inbound"] for entry in per_chat),
        "tokens": _counter_block(rows),
        "models": per_model,
        "chats": per_chat,
        "collection": _collection(user_id, now),
        "historical_completeness": "unknown",
        "cost": cost,
    }


def _collection(user_id: int, now: datetime) -> dict:
    """Scan freshness. No run on record is its own state, not a zero."""
    run = latest_run(user_id)
    if run is None:
        return {"state": "never_run"}
    finished = run.get("finished_at")
    parsed = _parse_aware(finished)
    age = max(0, int((now - parsed).total_seconds())) if parsed else None
    disclosures = {
        field: run.get(field, 0)
        for field in (
            "files_unmatched", "files_in_progress", "files_failed",
            "malformed_lines", "rows_rejected", "unattributed_requests",
            "unsupported_subagent_requests",
        )
    }
    disclosures["conflicts"] = run.get("conflicts") or {"session": 0, "chat": 0, "model": 0}
    return {
        "latest_scan_finished_at": finished,
        "scan_age_seconds": age,
        "outcome": run.get("outcome"),
        "disclosures": disclosures,
    }
