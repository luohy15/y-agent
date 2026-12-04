"""Repository for per-request transcript usage rows.

A batch folds to one write per request id, then lands in a few statements:
one advisory lock, one identity read, one multi-row insert, and a conflict
re-read only when the insert predicate refuses a key. A repeated request id
whose session, chat and model all match merges its counters in. A repeated id
where any of those three differs is left untouched and reported per field.
The check and the write share one lock, so two concurrent writers cannot both
decide the row is new and then merge into each other.
"""

from sqlalchemy import DateTime, Integer, String, bindparam, case, cast, desc, func, literal, or_, select, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from storage.database.base import get_db
from storage.entity.chat_request_usage import ChatRequestUsageEntity
from storage.util import get_unix_timestamp, get_utc_iso8601_timestamp


COUNTERS = (
    "input_tokens",
    "output_tokens",
    "cache_creation_tokens",
    "cache_read_tokens",
)
CUMULATIVE = tuple(f"cumulative_{name}" for name in COUNTERS)


def _present(column, incoming):
    """Each side with NULL replaced by the other side, so a missing counter
    never takes part in the comparison. Both NULL stays NULL."""
    return func.coalesce(column, incoming), func.coalesce(incoming, column)


def _greatest(dialect: str, column, incoming):
    """The larger present value. A NULL never erases a stored counter.

    PostgreSQL GREATEST ignores NULL arguments, but SQLite's scalar MAX returns
    NULL when any argument is NULL, which would wipe a counter a later partial
    record simply omitted. Each side falls back to the other first, so both
    dialects behave the same: a present value beats NULL, and two present
    values keep the larger one.
    """
    stored_side, incoming_side = _present(column, incoming)
    if dialect == "postgresql":
        return func.greatest(stored_side, incoming_side)
    return func.max(stored_side, incoming_side)


def _observed(existing, incoming):
    """`observed` when either side saw a usable usage dict, else `missing`.

    The two state strings do not sort into that order, so the rule is spelled
    out rather than taken from a comparison.
    """
    return case(
        ((existing == "observed") | (incoming == "observed"), literal("observed")),
        else_=literal("missing"),
    )


def _values(user_id: int, row: dict) -> dict:
    return {
        "user_id": user_id,
        "request_id": row["request_id"],
        "session_id": row["session_id"],
        "chat_id": row["chat_id"],
        "model": row["model"],
        "requested_at": row["requested_at"],
        "usage_state": row["usage_state"],
        **{name: row.get(name) for name in COUNTERS + CUMULATIVE},
        "applied_effort": row.get("applied_effort"),
        "backend": row.get("backend"),
        "duration_ms": row.get("duration_ms"),
    }


def _identity_conflict(existing: ChatRequestUsageEntity, row: dict) -> dict:
    return {
        "session": int(existing.session_id != row["session_id"]),
        "chat": int(existing.chat_id != row["chat_id"]),
        "model": int(existing.model != row["model"]),
    }


def _identity(row: dict) -> tuple:
    return (row["session_id"], row["chat_id"], row["model"])


def _larger(left, right):
    """The larger present counter. A NULL never replaces a present value."""
    if left is None:
        return right
    if right is None:
        return left
    return left if left >= right else right


def _merge_pending(pending: dict, row: dict) -> None:
    for name in COUNTERS + CUMULATIVE:
        pending[name] = _larger(pending.get(name), row.get(name))
    if row["usage_state"] == "observed":
        pending["usage_state"] = "observed"
    if pending.get("applied_effort") is None and row.get("applied_effort"):
        pending["applied_effort"] = row["applied_effort"]
    if pending.get("duration_ms") is None:
        pending["duration_ms"] = row.get("duration_ms")
    pending["requested_at"] = row["requested_at"]


def _add_conflicts(totals: dict, left: tuple, right: tuple, times: int = 1) -> None:
    totals["session"] += (left[0] != right[0]) * times
    totals["chat"] += (left[1] != right[1]) * times
    totals["model"] += (left[2] != right[2]) * times


# One statement, one array bind. ORDER BY is on this statement: the lock is
# taken as rows are projected, so overlapping batches lock in the same order.
_LOCK_REQUESTS = text(
    "SELECT pg_advisory_xact_lock(hashtextextended(key, 0)) "
    "FROM unnest(CAST(:keys AS text[])) AS key "
    "ORDER BY key"
).bindparams(bindparam("keys", type_=ARRAY(String())))


def _lock_requests(session, dialect: str, user_id: int, request_ids) -> None:
    """Serialize writers for these (owner, request id) keys until commit.

    PostgreSQL takes one transaction advisory lock per key, in sorted key
    order, so two overlapping batches cannot deadlock. SQLite allows one
    writer at a time for the whole database, so no extra lock is needed.
    """
    if dialect != "postgresql":
        return
    keys = sorted({f"{user_id}|{request_id}" for request_id in request_ids})
    if not keys:
        return
    session.execute(_LOCK_REQUESTS, {"keys": keys})


def _stored_identities(session, user_id: int, request_ids) -> dict:
    if not request_ids:
        return {}
    found = session.execute(
        select(
            ChatRequestUsageEntity.request_id,
            ChatRequestUsageEntity.session_id,
            ChatRequestUsageEntity.chat_id,
            ChatRequestUsageEntity.model,
        ).where(
            ChatRequestUsageEntity.user_id == user_id,
            ChatRequestUsageEntity.request_id.in_(list(request_ids)),
        )
    ).all()
    return {row.request_id: (row.session_id, row.chat_id, row.model) for row in found}


def _fold_group(stored: tuple | None, group: list[dict], conflicts: dict):
    """One write for this request id, and how many original rows it accepts.

    The stored identity, or the first row when nothing is stored, wins. A later
    row that matches it merges in (max counters, observed wins, last
    requested_at) and counts as accepted again. A later row that differs counts
    as a conflict and is not written. One insert cannot touch a key twice.
    """
    effective = stored
    pending = None
    accepted = 0
    for row in group:
        ident = _identity(row)
        if effective is None:
            effective = ident
            pending = dict(row)
            accepted += 1
            continue
        if ident == effective:
            if pending is None:
                pending = dict(row)
            else:
                _merge_pending(pending, row)
            accepted += 1
        else:
            _add_conflicts(conflicts, effective, ident)
    return pending, accepted


# Same merge as `_greatest` / `_observed`. A SQLAlchemy VALUES list compiles one
# bind per cell, which costs more than the round trip at a few hundred rows, so
# PostgreSQL sends one array per column instead.
_PG_UPSERT = text(
    """
    INSERT INTO chat_request_usage (
        user_id, request_id, session_id, chat_id, model, requested_at,
        input_tokens, output_tokens, cache_creation_tokens, cache_read_tokens,
        cumulative_input_tokens, cumulative_output_tokens,
        cumulative_cache_creation_tokens, cumulative_cache_read_tokens,
        usage_state, applied_effort, backend, duration_ms,
        created_at, updated_at, created_at_unix, updated_at_unix
    )
    SELECT
        :user_id, request_id, session_id, chat_id, model, requested_at,
        input_tokens, output_tokens, cache_creation_tokens, cache_read_tokens,
        cumulative_input_tokens, cumulative_output_tokens,
        cumulative_cache_creation_tokens, cumulative_cache_read_tokens,
        usage_state, applied_effort, backend, duration_ms,
        :stamp, :stamp, :stamp_unix, :stamp_unix
    FROM unnest(
        CAST(:request_id AS text[]),
        CAST(:session_id AS text[]),
        CAST(:chat_id AS text[]),
        CAST(:model AS text[]),
        CAST(:requested_at AS text[]),
        CAST(:input_tokens AS int[]),
        CAST(:output_tokens AS int[]),
        CAST(:cache_creation_tokens AS int[]),
        CAST(:cache_read_tokens AS int[]),
        CAST(:cumulative_input_tokens AS int[]),
        CAST(:cumulative_output_tokens AS int[]),
        CAST(:cumulative_cache_creation_tokens AS int[]),
        CAST(:cumulative_cache_read_tokens AS int[]),
        CAST(:usage_state AS text[]),
        CAST(:applied_effort AS text[]),
        CAST(:backend AS text[]),
        CAST(:duration_ms AS int[])
    ) AS incoming(
        request_id, session_id, chat_id, model, requested_at,
        input_tokens, output_tokens, cache_creation_tokens, cache_read_tokens,
        cumulative_input_tokens, cumulative_output_tokens,
        cumulative_cache_creation_tokens, cumulative_cache_read_tokens,
        usage_state, applied_effort, backend, duration_ms
    )
    ON CONFLICT (user_id, request_id) DO UPDATE SET
        input_tokens = GREATEST(
            COALESCE(chat_request_usage.input_tokens, EXCLUDED.input_tokens),
            COALESCE(EXCLUDED.input_tokens, chat_request_usage.input_tokens)),
        output_tokens = GREATEST(
            COALESCE(chat_request_usage.output_tokens, EXCLUDED.output_tokens),
            COALESCE(EXCLUDED.output_tokens, chat_request_usage.output_tokens)),
        cache_creation_tokens = GREATEST(
            COALESCE(chat_request_usage.cache_creation_tokens, EXCLUDED.cache_creation_tokens),
            COALESCE(EXCLUDED.cache_creation_tokens, chat_request_usage.cache_creation_tokens)),
        cache_read_tokens = GREATEST(
            COALESCE(chat_request_usage.cache_read_tokens, EXCLUDED.cache_read_tokens),
            COALESCE(EXCLUDED.cache_read_tokens, chat_request_usage.cache_read_tokens)),
        cumulative_input_tokens = GREATEST(
            COALESCE(chat_request_usage.cumulative_input_tokens, EXCLUDED.cumulative_input_tokens),
            COALESCE(EXCLUDED.cumulative_input_tokens, chat_request_usage.cumulative_input_tokens)),
        cumulative_output_tokens = GREATEST(
            COALESCE(chat_request_usage.cumulative_output_tokens, EXCLUDED.cumulative_output_tokens),
            COALESCE(EXCLUDED.cumulative_output_tokens, chat_request_usage.cumulative_output_tokens)),
        cumulative_cache_creation_tokens = GREATEST(
            COALESCE(chat_request_usage.cumulative_cache_creation_tokens, EXCLUDED.cumulative_cache_creation_tokens),
            COALESCE(EXCLUDED.cumulative_cache_creation_tokens, chat_request_usage.cumulative_cache_creation_tokens)),
        cumulative_cache_read_tokens = GREATEST(
            COALESCE(chat_request_usage.cumulative_cache_read_tokens, EXCLUDED.cumulative_cache_read_tokens),
            COALESCE(EXCLUDED.cumulative_cache_read_tokens, chat_request_usage.cumulative_cache_read_tokens)),
        usage_state = CASE
            WHEN chat_request_usage.usage_state = 'observed'
              OR EXCLUDED.usage_state = 'observed'
            THEN 'observed' ELSE 'missing' END,
        requested_at = EXCLUDED.requested_at,
        applied_effort = COALESCE(chat_request_usage.applied_effort, EXCLUDED.applied_effort),
        backend = COALESCE(chat_request_usage.backend, EXCLUDED.backend),
        duration_ms = COALESCE(chat_request_usage.duration_ms, EXCLUDED.duration_ms),
        updated_at = :stamp,
        updated_at_unix = :stamp_unix
    WHERE chat_request_usage.session_id = EXCLUDED.session_id
      AND chat_request_usage.chat_id = EXCLUDED.chat_id
      AND chat_request_usage.model = EXCLUDED.model
    RETURNING request_id
    """
).bindparams(
    bindparam("request_id", type_=ARRAY(String())),
    bindparam("session_id", type_=ARRAY(String())),
    bindparam("chat_id", type_=ARRAY(String())),
    bindparam("model", type_=ARRAY(String())),
    bindparam("requested_at", type_=ARRAY(String())),
    bindparam("usage_state", type_=ARRAY(String())),
    bindparam("applied_effort", type_=ARRAY(String())),
    bindparam("backend", type_=ARRAY(String())),
    bindparam("duration_ms", type_=ARRAY(Integer())),
    bindparam("input_tokens", type_=ARRAY(Integer())),
    bindparam("output_tokens", type_=ARRAY(Integer())),
    bindparam("cache_creation_tokens", type_=ARRAY(Integer())),
    bindparam("cache_read_tokens", type_=ARRAY(Integer())),
    bindparam("cumulative_input_tokens", type_=ARRAY(Integer())),
    bindparam("cumulative_output_tokens", type_=ARRAY(Integer())),
    bindparam("cumulative_cache_creation_tokens", type_=ARRAY(Integer())),
    bindparam("cumulative_cache_read_tokens", type_=ARRAY(Integer())),
)


def _write_rows_pg(session, user_id: int, rows: list[dict]) -> set:
    stamp = get_utc_iso8601_timestamp()
    written = session.execute(
        _PG_UPSERT,
        {
            "user_id": user_id,
            "stamp": stamp,
            "stamp_unix": get_unix_timestamp(),
            "request_id": [row["request_id"] for row in rows],
            "session_id": [row["session_id"] for row in rows],
            "chat_id": [row["chat_id"] for row in rows],
            "model": [row["model"] for row in rows],
            "requested_at": [row["requested_at"] for row in rows],
            "usage_state": [row["usage_state"] for row in rows],
            "applied_effort": [row.get("applied_effort") for row in rows],
            "backend": [row.get("backend") for row in rows],
            "duration_ms": [row.get("duration_ms") for row in rows],
            **{name: [row.get(name) for row in rows] for name in COUNTERS + CUMULATIVE},
        },
    ).all()
    return {row[0] for row in written}


def _write_rows(session, dialect: str, user_id: int, rows: list[dict]) -> set:
    if not rows:
        return set()
    if dialect == "postgresql":
        return _write_rows_pg(session, user_id, rows)
    insert = sqlite_insert(ChatRequestUsageEntity).values(
        [_values(user_id, row) for row in rows]
    )
    excluded = insert.excluded
    stored = ChatRequestUsageEntity
    same_identity = (
        (stored.session_id == excluded.session_id)
        & (stored.chat_id == excluded.chat_id)
        & (stored.model == excluded.model)
    )
    merge = {
        name: _greatest(dialect, getattr(stored, name), getattr(excluded, name))
        for name in COUNTERS + CUMULATIVE
    }
    written = session.execute(
        insert.on_conflict_do_update(
            index_elements=["user_id", "request_id"],
            set_={
                **merge,
                "usage_state": _observed(stored.usage_state, excluded.usage_state),
                "requested_at": excluded.requested_at,
                "applied_effort": func.coalesce(stored.applied_effort, excluded.applied_effort),
                "backend": func.coalesce(stored.backend, excluded.backend),
                "duration_ms": func.coalesce(stored.duration_ms, excluded.duration_ms),
                # A conflict-clause update skips ORM onupdate hooks.
                "updated_at": get_utc_iso8601_timestamp(),
                "updated_at_unix": get_unix_timestamp(),
            },
            where=same_identity,
        ).returning(stored.request_id)
    ).all()
    return {row[0] for row in written}


def _apply(session, user_id: int, row: dict) -> dict:
    """Write one row and report what happened to it.

    The lock is taken before reading the stored identity, and the insert's
    conflict clause repeats the same condition: it merges only when the stored
    session, chat and model all match. A conflict writes nothing. Because the
    lock is held until commit, a second writer blocks until it can see the
    first writer's row, so it counts the conflict instead of merging into it.
    """
    dialect = session.get_bind().dialect.name
    _lock_requests(session, dialect, user_id, [row["request_id"]])

    existing = session.execute(
        select(ChatRequestUsageEntity)
        .where(
            ChatRequestUsageEntity.user_id == user_id,
            ChatRequestUsageEntity.request_id == row["request_id"],
        )
    ).scalar_one_or_none()
    if existing is not None:
        conflict = _identity_conflict(existing, row)
        if any(conflict.values()):
            return {"accepted": False, "conflicts": conflict}

    insert = pg_insert if dialect == "postgresql" else sqlite_insert
    stmt = insert(ChatRequestUsageEntity).values(**_values(user_id, row))
    excluded = stmt.excluded
    stored = ChatRequestUsageEntity
    same_identity = (
        (stored.session_id == excluded.session_id)
        & (stored.chat_id == excluded.chat_id)
        & (stored.model == excluded.model)
    )
    merge = {
        name: _greatest(dialect, getattr(stored, name), getattr(excluded, name))
        for name in COUNTERS + CUMULATIVE
    }
    written = session.execute(
        stmt.on_conflict_do_update(
            index_elements=["user_id", "request_id"],
            set_={
                **merge,
                "usage_state": _observed(stored.usage_state, excluded.usage_state),
                "requested_at": excluded.requested_at,
                "applied_effort": func.coalesce(stored.applied_effort, excluded.applied_effort),
                "backend": func.coalesce(stored.backend, excluded.backend),
                "duration_ms": func.coalesce(stored.duration_ms, excluded.duration_ms),
                # A conflict-clause update skips ORM onupdate hooks.
                "updated_at": get_utc_iso8601_timestamp(),
                "updated_at_unix": get_unix_timestamp(),
            },
            where=same_identity,
        ).returning(stored.id)
    ).first()
    if written is None:
        # The conflict predicate refused the merge: another writer stored a
        # different identity first. Report it the same way as above.
        session.expire_all()
        existing = session.execute(
            select(ChatRequestUsageEntity).where(
                ChatRequestUsageEntity.user_id == user_id,
                ChatRequestUsageEntity.request_id == row["request_id"],
            )
        ).scalar_one()
        return {"accepted": False, "conflicts": _identity_conflict(existing, row)}
    return {"accepted": True, "conflicts": {"session": 0, "chat": 0, "model": 0}}


def upsert_rows(user_id: int, rows: list[dict]) -> dict:
    """Insert or merge each row. Returns accepted and per-field conflict counts.

    `accepted` counts rows newly inserted or merged. A row whose stored
    session, chat or model differs is not written; each differing field is
    counted on its own, so one row can add to more than one counter.
    """
    accepted = 0
    conflicts = {"session": 0, "chat": 0, "model": 0}
    if not rows:
        return {"accepted": accepted, "conflicts": conflicts}

    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(row["request_id"], []).append(row)

    with get_db() as session:
        dialect = session.get_bind().dialect.name
        _lock_requests(session, dialect, user_id, list(groups))
        stored = _stored_identities(session, user_id, list(groups))
        pending = []
        accepted_by_id = {}
        for request_id, group in groups.items():
            folded, count = _fold_group(stored.get(request_id), group, conflicts)
            if folded is not None:
                pending.append(folded)
                accepted_by_id[request_id] = count
        written = _write_rows(session, dialect, user_id, pending)
        missing = [row for row in pending if row["request_id"] not in written]
        if missing:
            fresh = _stored_identities(
                session, user_id, [row["request_id"] for row in missing]
            )
            for row in missing:
                # The predicate refused the merge: another writer stored a
                # different identity after the pre-read (or the lock was not
                # taken). Every folded row shared the identity we tried to write.
                ident = fresh.get(row["request_id"])
                times = accepted_by_id[row["request_id"]]
                if ident is None or ident == _identity(row):
                    accepted += times
                else:
                    _add_conflicts(conflicts, ident, _identity(row), times)
        for request_id in written:
            accepted += accepted_by_id[request_id]
    return {"accepted": accepted, "conflicts": conflicts}


def rows_for_chats(user_id: int, chat_ids: list[str]) -> list[ChatRequestUsageEntity]:
    """Every usage row belonging to these chats, for one owner."""
    if not chat_ids:
        return []
    with get_db() as session:
        return list(session.scalars(
            select(ChatRequestUsageEntity)
            .where(
                ChatRequestUsageEntity.user_id == user_id,
                ChatRequestUsageEntity.chat_id.in_(chat_ids),
            )
        ).all())


def rows_for_backend(user_id: int, backend: str, start, end) -> list[dict]:
    """Turn rows one backend produced in the half-open [start, end) window.

    Returns plain dicts for the non-relay usage aggregation (todo 4463). A
    counter is None when that turn's usage was not observed.

    Rows written before the `backend` column existed are matched by their
    documented `<backend>-<chat>-<started>` request-id prefix instead of being
    backfilled. The row stays the same row: the prefix match only widens the
    read, and a later re-record merges on (user, request_id).
    """
    requested_at = cast(ChatRequestUsageEntity.requested_at, DateTime(timezone=True))
    with get_db() as session:
        found = session.execute(
            select(
                ChatRequestUsageEntity.requested_at,
                ChatRequestUsageEntity.model,
                ChatRequestUsageEntity.input_tokens,
                ChatRequestUsageEntity.output_tokens,
                ChatRequestUsageEntity.cache_creation_tokens,
                ChatRequestUsageEntity.cache_read_tokens,
                ChatRequestUsageEntity.usage_state,
            ).where(
                ChatRequestUsageEntity.user_id == user_id,
                or_(
                    ChatRequestUsageEntity.backend == backend,
                    ChatRequestUsageEntity.request_id.startswith(f"{backend}-", autoescape=True),
                ),
                requested_at >= start,
                requested_at < end,
            )
        ).all()
    return [dict(row._mapping) for row in found]


def activity_for_chats(user_id: int, chat_ids: list[str]) -> dict[str, dict]:
    """Turns and Requests per chat, summed across the derived activity rows.

    Requests are attributed assistant messages (todo 4483), so for an agy chat
    this is its observed request count; `turns` keeps its answered-prompt
    meaning.
    """
    if not chat_ids:
        return {}
    from storage.entity.chat_model_activity import ChatModelActivityEntity

    with get_db() as session:
        grouped = session.execute(
            select(
                ChatModelActivityEntity.chat_id,
                func.coalesce(func.sum(ChatModelActivityEntity.turns), 0),
                func.coalesce(func.sum(ChatModelActivityEntity.requests), 0),
            )
            .where(
                ChatModelActivityEntity.user_id == user_id,
                ChatModelActivityEntity.chat_id.in_(chat_ids),
            )
            .group_by(ChatModelActivityEntity.chat_id)
        ).all()
    return {
        chat_id: {"turns": int(turns), "requests": int(requests)}
        for chat_id, turns, requests in grouped
    }


def activity_by_model(user_id: int, chat_ids: list[str]) -> dict[str, dict]:
    """Turns and Requests per model, summed across the derived activity rows."""
    if not chat_ids:
        return {}
    from storage.entity.chat_model_activity import ChatModelActivityEntity

    with get_db() as session:
        grouped = session.execute(
            select(
                ChatModelActivityEntity.model,
                func.coalesce(func.sum(ChatModelActivityEntity.turns), 0),
                func.coalesce(func.sum(ChatModelActivityEntity.requests), 0),
            )
            .where(
                ChatModelActivityEntity.user_id == user_id,
                ChatModelActivityEntity.chat_id.in_(chat_ids),
            )
            .group_by(ChatModelActivityEntity.model)
        ).all()
    return {
        model: {"turns": int(turns), "requests": int(requests)}
        for model, turns, requests in grouped
    }


# Local to the surrounding transaction. 250ms bounds this lookup only; the caller
# restores the previous timeout before releasing the savepoint.
_LOOKUP_TIMEOUT = "250ms"


def latest_session_rows_stmt():
    """Newest two rows for one owner, chat, and session. No usage_state prefilter.

    Timestamp cast keeps chronological order when fractional precision differs.
    `request_id` only stabilizes the pair; a tie is rejected by the caller.
    """
    requested_at = cast(ChatRequestUsageEntity.requested_at, DateTime(timezone=True))
    return (
        select(
            ChatRequestUsageEntity.request_id,
            ChatRequestUsageEntity.session_id,
            ChatRequestUsageEntity.chat_id,
            ChatRequestUsageEntity.requested_at,
            ChatRequestUsageEntity.usage_state,
            ChatRequestUsageEntity.input_tokens,
            ChatRequestUsageEntity.cache_read_tokens,
            ChatRequestUsageEntity.cache_creation_tokens,
        )
        .where(
            ChatRequestUsageEntity.user_id == bindparam("user_id"),
            ChatRequestUsageEntity.chat_id == bindparam("chat_id"),
            ChatRequestUsageEntity.session_id == bindparam("session_id"),
        )
        .order_by(desc(requested_at), ChatRequestUsageEntity.request_id.asc())
        .limit(2)
    )


def read_latest_session_rows(session, user_id: int, chat_id: str, session_id: str):
    """One bounded read inside a savepoint. None means the lookup failed closed.

    A statement error rolls the savepoint back so the caller's transaction stays
    usable. Restoring the previous timeout is required: releasing the savepoint
    would otherwise keep the 250ms limit for the rest of that transaction.
    """
    from loguru import logger

    nested = session.begin_nested()
    try:
        previous = session.execute(text("SELECT current_setting('statement_timeout')")).scalar()
        session.execute(
            text("SELECT set_config('statement_timeout', :timeout, true)"),
            {"timeout": _LOOKUP_TIMEOUT},
        )
        rows = list(session.execute(
            latest_session_rows_stmt(),
            {"user_id": user_id, "chat_id": chat_id, "session_id": session_id},
        ).all())
        session.execute(
            text("SELECT set_config('statement_timeout', :timeout, true)"),
            {"timeout": previous if previous else "0"},
        )
        nested.commit()
        return rows
    except Exception:
        # If rollback itself fails, propagate it rather than continue an aborted transaction.
        nested.rollback()
        logger.warning("resume_gate request_usage lookup failed: request_usage_lookup_failed")
        return None


def latest_session_rows(user_id: int, chat_id: str, session_id: str, session=None):
    """Read with the caller's transaction, or a short read of our own."""
    if session is not None:
        return read_latest_session_rows(session, user_id, chat_id, session_id)
    with get_db() as owned:
        return read_latest_session_rows(owned, user_id, chat_id, session_id)


def latest_usage_row(user_id: int, chat_id: str, session_id: str, exclude_request_id: str):
    """Newest row with a usable counter for this owner, chat and session.

    A request-only row (steered or interrupted turn, todo 4483) has NULL
    counters and no cumulative total, so it cannot anchor a delta: skip it and
    return the newest row that carries either. Order is requested_at
    descending, then id descending. The timestamp cast keeps chronological
    order when fractional precision differs. Returns the counter and cumulative
    columns, or None.
    """
    if not user_id or not chat_id or not session_id or not exclude_request_id:
        return None
    requested_at = cast(ChatRequestUsageEntity.requested_at, DateTime(timezone=True))
    usable = [
        getattr(ChatRequestUsageEntity, name).isnot(None)
        for name in COUNTERS + CUMULATIVE
    ]
    with get_db() as session:
        row = session.scalars(
            select(ChatRequestUsageEntity)
            .where(
                ChatRequestUsageEntity.user_id == user_id,
                ChatRequestUsageEntity.chat_id == chat_id,
                ChatRequestUsageEntity.session_id == session_id,
                ChatRequestUsageEntity.request_id != exclude_request_id,
                or_(*usable),
            )
            .order_by(desc(requested_at), desc(ChatRequestUsageEntity.id))
            .limit(1)
        ).first()
        if row is None:
            return None
        return {
            "request_id": row.request_id,
            **{name: getattr(row, name) for name in COUNTERS + CUMULATIVE},
        }
