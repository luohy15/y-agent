"""Append-only request-detail ledger repository (todo 4570, 5146).

A repeat ingest of `(user_id, request_id)` is a no-op: `ON CONFLICT DO
NOTHING`, never an overwrite. Reads are bounded by the caller's window.
"""

from datetime import datetime

from sqlalchemy import case as sa_case
from sqlalchemy import func as sa_func
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from storage.database.base import get_db
from storage.entity.model_request_usage import ModelRequestUsageEntity

_COUNTERS = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
)

_COLUMNS = (
    "user_id",
    "occurred_at",
    "recorded_at",
    "provider",
    "basis",
    "backend",
    "model",
    "request_id",
    "chat_id",
    "session_id",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "duration_ms",
    "cost_usd",
    "cost_basis",
    "effort",
    "upstream_provider",
)


def _values(row: dict) -> dict:
    return {name: row.get(name) for name in _COLUMNS}


def insert_rows(rows: list[dict]) -> int:
    """Insert rows, ignoring any `(user_id, request_id)` already stored."""
    if not rows:
        return 0
    inserted = 0
    with get_db() as session:
        dialect = session.get_bind().dialect.name
        insert = pg_insert if dialect == "postgresql" else sqlite_insert
        for row in rows:
            stmt = (
                insert(ModelRequestUsageEntity)
                .values(**_values(row))
                .on_conflict_do_nothing(index_elements=["user_id", "request_id"])
                .returning(ModelRequestUsageEntity.id)
            )
            if session.execute(stmt).first() is not None:
                inserted += 1
        session.flush()
        return inserted


def _hourly_aggregate_query(user_id: str, start: datetime, end: datetime,
                            tz_name: str, providers=None):
    """Select statement folding ledger rows per (provider, backend, local hour, model)."""
    local_hour = sa_func.date_trunc(
        "hour", sa_func.timezone(tz_name, ModelRequestUsageEntity.occurred_at),
    )
    model_expr = sa_func.coalesce(
        sa_func.nullif(ModelRequestUsageEntity.model, ""), "*",
    )
    backend_expr = sa_func.coalesce(ModelRequestUsageEntity.backend, "")

    def _positive_sum(column):
        return sa_func.coalesce(
            sa_func.sum(sa_case((column > 0, column), else_=0)), 0,
        )

    basis = sa_func.coalesce(
        sa_func.nullif(ModelRequestUsageEntity.cost_basis, ""), "unknown",
    )
    timed = ModelRequestUsageEntity.duration_ms > 0
    query = select(
        ModelRequestUsageEntity.provider.label("provider"),
        backend_expr.label("backend"),
        local_hour.label("local_hour"),
        model_expr.label("model"),
        _positive_sum(ModelRequestUsageEntity.input_tokens).label("input_tokens"),
        _positive_sum(ModelRequestUsageEntity.output_tokens).label("output_tokens"),
        _positive_sum(ModelRequestUsageEntity.cache_read_tokens).label("cache_read_tokens"),
        _positive_sum(ModelRequestUsageEntity.cache_write_tokens).label("cache_write_tokens"),
        sa_func.count().label("requests"),
        sa_func.sum(ModelRequestUsageEntity.cost_usd).label("cost"),
        sa_func.sum(sa_case(
            (timed, ModelRequestUsageEntity.duration_ms), else_=0,
        )).label("duration_ms"),
        sa_func.sum(sa_case(
            (timed & (ModelRequestUsageEntity.output_tokens > 0),
             ModelRequestUsageEntity.output_tokens),
            else_=0,
        )).label("timed_output_tokens"),
        sa_func.bool_or(basis == "unknown").label("has_unknown_basis"),
        sa_func.bool_or(basis == "estimated").label("has_estimated_basis"),
    ).where(
        ModelRequestUsageEntity.user_id == user_id,
        ModelRequestUsageEntity.occurred_at >= start,
        ModelRequestUsageEntity.occurred_at < end,
    )
    if providers:
        query = query.where(ModelRequestUsageEntity.provider.in_(list(providers)))
    return query.group_by(
        ModelRequestUsageEntity.provider, backend_expr, local_hour, model_expr,
    ).order_by(
        local_hour, ModelRequestUsageEntity.provider, backend_expr, model_expr,
    )


def aggregate_hourly_between(user_id: str, start: datetime, end: datetime,
                             tz_name: str, providers=None):
    """Hourly ledger aggregates per (provider, backend, local hour, model) in SQL.

    `local_hour` is the naive local wall-clock hour in `tz_name`; callers turn
    it into UTC window starts. Returns None when the database dialect is not
    PostgreSQL, keeping the in-Python fallback path on SQLite.
    """
    with get_db() as session:
        if session.get_bind().dialect.name != "postgresql":
            return None
        query = _hourly_aggregate_query(user_id, start, end, tz_name, providers)
        return list(session.execute(query).all())


def list_between(user_id: str, start: datetime, end: datetime, providers=None) -> list[ModelRequestUsageEntity]:
    """Rows for one public user id in `[start, end)`."""
    with get_db() as session:
        query = select(ModelRequestUsageEntity).where(
            ModelRequestUsageEntity.user_id == user_id,
            ModelRequestUsageEntity.occurred_at >= start,
            ModelRequestUsageEntity.occurred_at < end,
        )
        if providers:
            query = query.where(ModelRequestUsageEntity.provider.in_(list(providers)))
        rows = session.execute(query).scalars().all()
        session.expunge_all()
        return list(rows)


def counter_totals_between(user_id: str, start: datetime, end: datetime,
                           providers=None) -> dict:
    """Summed token counters for one public user id in `[start, end)`.

    NULL counters contribute zero, matching the window rollup's reading.
    """
    columns = (
        "input_tokens",
        "output_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
    )
    query = select(*(
        sa_func.coalesce(sa_func.sum(getattr(ModelRequestUsageEntity, name)), 0)
        for name in columns
    )).where(
        ModelRequestUsageEntity.user_id == user_id,
        ModelRequestUsageEntity.occurred_at >= start,
        ModelRequestUsageEntity.occurred_at < end,
    )
    if providers:
        query = query.where(ModelRequestUsageEntity.provider.in_(list(providers)))
    with get_db() as session:
        row = session.execute(query).one()
    return {name: int(value or 0) for name, value in zip(columns, row, strict=True)}


def count_between(user_id: str, start: datetime, end: datetime) -> int:
    with get_db() as session:
        return int(
            session.execute(
                select(sa_func.count()).select_from(ModelRequestUsageEntity).where(
                    ModelRequestUsageEntity.user_id == user_id,
                    ModelRequestUsageEntity.occurred_at >= start,
                    ModelRequestUsageEntity.occurred_at < end,
                )
            ).scalar_one()
        )


# Columns the upstream-provider aggregation reads. Selecting only these skips
# ORM entity hydration on a window that can hold tens of thousands of rows.
_UPSTREAM_COLUMNS = (
    ModelRequestUsageEntity.occurred_at,
    ModelRequestUsageEntity.chat_id,
    ModelRequestUsageEntity.provider,
    ModelRequestUsageEntity.backend,
    ModelRequestUsageEntity.model,
    ModelRequestUsageEntity.upstream_provider,
    ModelRequestUsageEntity.input_tokens,
    ModelRequestUsageEntity.cache_read_tokens,
    ModelRequestUsageEntity.cache_write_tokens,
)


def list_upstream_columns(user_id: str, start: datetime | None = None,
                          end: datetime | None = None,
                          chat_id: str | None = None) -> list:
    """Bounded column rows for read-time upstream-provider aggregation (todo 4758).

    `start` / `end` are optional so one chat can be read across the whole
    ledger; every windowed caller passes both.
    """
    with get_db() as session:
        query = select(*_UPSTREAM_COLUMNS).where(
            ModelRequestUsageEntity.user_id == user_id,
        )
        if start is not None:
            query = query.where(ModelRequestUsageEntity.occurred_at >= start)
        if end is not None:
            query = query.where(ModelRequestUsageEntity.occurred_at < end)
        if chat_id:
            query = query.where(ModelRequestUsageEntity.chat_id == chat_id)
        return [tuple(row) for row in session.execute(query).all()]


def session_request_aggregates(user_id: str, chat_id: str, session_id: str) -> dict:
    """Request-level aggregates over one session's ledger rows (todo 5146).

    An empty `session_id` selects inline rows whose ledger `session_id` is
    NULL. Returns the `chat_model_activity` request-group columns.
    """
    prompt_known = (
        ModelRequestUsageEntity.input_tokens.isnot(None)
        & ModelRequestUsageEntity.cache_read_tokens.isnot(None)
        & ModelRequestUsageEntity.cache_write_tokens.isnot(None)
    )
    clauses = [
        ModelRequestUsageEntity.user_id == user_id,
        ModelRequestUsageEntity.chat_id == chat_id,
    ]
    if session_id == "":
        clauses.append(ModelRequestUsageEntity.session_id.is_(None))
        clauses.append(ModelRequestUsageEntity.basis == "local_http")
    else:
        clauses.append(ModelRequestUsageEntity.session_id == session_id)

    def _missing(column):
        return sa_func.coalesce(
            sa_func.sum(sa_case((column.is_(None), 1), else_=0)), 0,
        )

    query = select(
        sa_func.count().label("requests"),
        sa_func.coalesce(sa_func.sum(sa_case((prompt_known, 1), else_=0)), 0).label("requests_with_prompt"),
        sa_func.coalesce(sa_func.sum(ModelRequestUsageEntity.input_tokens), 0).label("input_tokens"),
        sa_func.coalesce(sa_func.sum(ModelRequestUsageEntity.output_tokens), 0).label("output_tokens"),
        sa_func.coalesce(sa_func.sum(ModelRequestUsageEntity.cache_read_tokens), 0).label("cache_read_tokens"),
        sa_func.coalesce(sa_func.sum(ModelRequestUsageEntity.cache_write_tokens), 0).label("cache_write_tokens"),
        _missing(ModelRequestUsageEntity.input_tokens).label("missing_input_tokens"),
        _missing(ModelRequestUsageEntity.output_tokens).label("missing_output_tokens"),
        _missing(ModelRequestUsageEntity.cache_read_tokens).label("missing_cache_read_tokens"),
        _missing(ModelRequestUsageEntity.cache_write_tokens).label("missing_cache_write_tokens"),
        sa_func.coalesce(sa_func.sum(ModelRequestUsageEntity.duration_ms), 0).label("duration_ms"),
    ).where(*clauses)
    with get_db() as session:
        row = session.execute(query).one()
    return {
        "requests": int(row.requests or 0),
        "requests_with_prompt": int(row.requests_with_prompt or 0),
        "input_tokens": int(row.input_tokens or 0),
        "output_tokens": int(row.output_tokens or 0),
        "cache_read_tokens": int(row.cache_read_tokens or 0),
        "cache_write_tokens": int(row.cache_write_tokens or 0),
        "missing_input_tokens": int(row.missing_input_tokens or 0),
        "missing_output_tokens": int(row.missing_output_tokens or 0),
        "missing_cache_read_tokens": int(row.missing_cache_read_tokens or 0),
        "missing_cache_write_tokens": int(row.missing_cache_write_tokens or 0),
        "duration_ms": int(row.duration_ms or 0),
    }


def latest_request_id_for_session(user_id: str, chat_id: str, session_id: str) -> str | None:
    """Latest observed ledger request id for one session (missing rows skipped)."""
    observed = (
        ModelRequestUsageEntity.input_tokens.isnot(None)
        | ModelRequestUsageEntity.output_tokens.isnot(None)
        | ModelRequestUsageEntity.cache_read_tokens.isnot(None)
        | ModelRequestUsageEntity.cache_write_tokens.isnot(None)
    )
    clauses = [
        ModelRequestUsageEntity.user_id == user_id,
        ModelRequestUsageEntity.chat_id == chat_id,
        observed,
    ]
    if session_id == "":
        clauses.append(ModelRequestUsageEntity.session_id.is_(None))
        clauses.append(ModelRequestUsageEntity.basis == "local_http")
    else:
        clauses.append(ModelRequestUsageEntity.session_id == session_id)
    with get_db() as session:
        return session.execute(
            select(ModelRequestUsageEntity.request_id).where(*clauses)
            .order_by(ModelRequestUsageEntity.occurred_at.desc(), ModelRequestUsageEntity.id.desc())
            .limit(1)
        ).scalar_one_or_none()


def chat_request_page(user_id: str, chat_id: str, offset: int, limit: int):
    """(total, rows) of ledger request items for one chat, oldest first."""
    with get_db() as session:
        total = int(session.execute(
            select(sa_func.count()).select_from(ModelRequestUsageEntity).where(
                ModelRequestUsageEntity.user_id == user_id,
                ModelRequestUsageEntity.chat_id == chat_id,
            )
        ).scalar_one())
        rows = session.execute(
            select(
                ModelRequestUsageEntity.request_id,
                ModelRequestUsageEntity.session_id,
                ModelRequestUsageEntity.model,
                ModelRequestUsageEntity.occurred_at,
                ModelRequestUsageEntity.input_tokens,
                ModelRequestUsageEntity.output_tokens,
                ModelRequestUsageEntity.cache_read_tokens,
                ModelRequestUsageEntity.cache_write_tokens,
            ).where(
                ModelRequestUsageEntity.user_id == user_id,
                ModelRequestUsageEntity.chat_id == chat_id,
            ).order_by(
                ModelRequestUsageEntity.occurred_at.asc(),
                ModelRequestUsageEntity.id.asc(),
            ).offset(offset).limit(limit)
        ).all()
    return total, rows


def model_totals_for_chats(user_id: str, chat_ids: list[str]) -> list[dict]:
    """Per-model request aggregates over a set of chats, for trace usage."""
    if not chat_ids:
        return []
    clauses = [
        ModelRequestUsageEntity.user_id == user_id,
        ModelRequestUsageEntity.chat_id.in_(chat_ids),
    ]

    def _sum(column):
        return sa_func.coalesce(sa_func.sum(column), 0)

    def _missing(column):
        return sa_func.coalesce(
            sa_func.sum(sa_case((column.is_(None), 1), else_=0)), 0,
        )

    query = select(
        ModelRequestUsageEntity.model.label("model"),
        sa_func.count().label("requests"),
        _sum(ModelRequestUsageEntity.input_tokens).label("input_tokens"),
        _sum(ModelRequestUsageEntity.output_tokens).label("output_tokens"),
        _sum(ModelRequestUsageEntity.cache_read_tokens).label("cache_read_tokens"),
        _sum(ModelRequestUsageEntity.cache_write_tokens).label("cache_write_tokens"),
        _missing(ModelRequestUsageEntity.input_tokens).label("missing_input_tokens"),
        _missing(ModelRequestUsageEntity.output_tokens).label("missing_output_tokens"),
        _missing(ModelRequestUsageEntity.cache_read_tokens).label("missing_cache_read_tokens"),
        _missing(ModelRequestUsageEntity.cache_write_tokens).label("missing_cache_write_tokens"),
        sa_func.coalesce(sa_func.sum(ModelRequestUsageEntity.duration_ms), 0).label("duration_ms"),
    ).where(*clauses).group_by(ModelRequestUsageEntity.model).order_by(ModelRequestUsageEntity.model.asc())
    with get_db() as session:
        rows = session.execute(query).all()
    return [
        {
            "model": row.model,
            "requests": int(row.requests or 0),
            "input_tokens": int(row.input_tokens or 0),
            "output_tokens": int(row.output_tokens or 0),
            "cache_read_tokens": int(row.cache_read_tokens or 0),
            "cache_write_tokens": int(row.cache_write_tokens or 0),
            "missing_input_tokens": int(row.missing_input_tokens or 0),
            "missing_output_tokens": int(row.missing_output_tokens or 0),
            "missing_cache_read_tokens": int(row.missing_cache_read_tokens or 0),
            "missing_cache_write_tokens": int(row.missing_cache_write_tokens or 0),
            "duration_ms": int(row.duration_ms or 0),
        }
        for row in rows
    ]
