"""Append-only request-detail ledger repository (todo 4570).

A repeat ingest of `(source, request_id)` is a no-op: `ON CONFLICT DO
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

_COLUMNS = (
    "user_id",
    "occurred_at",
    "recorded_at",
    "source",
    "basis",
    "backend",
    "model",
    "request_id",
    "chat_id",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "duration_ms",
    "cost_usd",
    "cost_basis",
    "provider",
)


def _values(row: dict) -> dict:
    return {name: row.get(name) for name in _COLUMNS}


def insert_rows(rows: list[dict]) -> int:
    """Insert rows, ignoring any `(source, request_id)` already stored."""
    if not rows:
        return 0
    with get_db() as session:
        dialect = session.get_bind().dialect.name
        insert = pg_insert if dialect == "postgresql" else sqlite_insert
        for row in rows:
            stmt = (
                insert(ModelRequestUsageEntity)
                .values(**_values(row))
                .on_conflict_do_nothing(index_elements=["source", "request_id"])
            )
            session.execute(stmt)
        session.flush()
        return len(rows)


def _hourly_aggregate_query(user_id: str, start: datetime, end: datetime,
                            tz_name: str, sources=None):
    """Select statement folding ledger rows per (source, local hour, model)."""
    local_hour = sa_func.date_trunc(
        "hour", sa_func.timezone(tz_name, ModelRequestUsageEntity.occurred_at),
    )
    model_expr = sa_func.coalesce(
        sa_func.nullif(ModelRequestUsageEntity.model, ""), "*",
    )

    def _positive_sum(column):
        return sa_func.coalesce(
            sa_func.sum(sa_case((column > 0, column), else_=0)), 0,
        )

    basis = sa_func.coalesce(
        sa_func.nullif(ModelRequestUsageEntity.cost_basis, ""), "unknown",
    )
    timed = ModelRequestUsageEntity.duration_ms > 0
    query = select(
        ModelRequestUsageEntity.source.label("source"),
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
        sa_func.bool_and(basis == "estimated").label("all_estimated_basis"),
    ).where(
        ModelRequestUsageEntity.user_id == user_id,
        ModelRequestUsageEntity.occurred_at >= start,
        ModelRequestUsageEntity.occurred_at < end,
    )
    if sources:
        query = query.where(ModelRequestUsageEntity.source.in_(list(sources)))
    return query.group_by(
        ModelRequestUsageEntity.source, local_hour, model_expr,
    ).order_by(
        local_hour, ModelRequestUsageEntity.source, model_expr,
    )


def aggregate_hourly_between(user_id: str, start: datetime, end: datetime,
                             tz_name: str, sources=None):
    """Hourly ledger aggregates per (source, local hour, model) in SQL.

    `local_hour` is the naive local wall-clock hour in `tz_name`; callers turn
    it into UTC window starts. Returns None when the database dialect is not
    PostgreSQL, keeping the in-Python fallback path on SQLite.
    """
    with get_db() as session:
        if session.get_bind().dialect.name != "postgresql":
            return None
        query = _hourly_aggregate_query(user_id, start, end, tz_name, sources)
        return list(session.execute(query).all())


def list_between(user_id: str, start: datetime, end: datetime, sources=None) -> list[ModelRequestUsageEntity]:
    """Rows for one public user id in `[start, end)`."""
    with get_db() as session:
        query = select(ModelRequestUsageEntity).where(
            ModelRequestUsageEntity.user_id == user_id,
            ModelRequestUsageEntity.occurred_at >= start,
            ModelRequestUsageEntity.occurred_at < end,
        )
        if sources:
            query = query.where(ModelRequestUsageEntity.source.in_(list(sources)))
        rows = session.execute(query).scalars().all()
        session.expunge_all()
        return list(rows)


def counter_totals_between(user_id: str, start: datetime, end: datetime,
                           sources=None) -> dict:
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
    if sources:
        query = query.where(ModelRequestUsageEntity.source.in_(list(sources)))
    with get_db() as session:
        row = session.execute(query).one()
    return {name: int(value or 0) for name, value in zip(columns, row, strict=True)}


def count_between(user_id: str, start: datetime, end: datetime) -> int:
    from sqlalchemy import func as sa_func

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


# Columns the provider aggregation reads. Selecting only these skips ORM
# entity hydration on a window that can hold tens of thousands of rows.
_PROVIDER_COLUMNS = (
    ModelRequestUsageEntity.occurred_at,
    ModelRequestUsageEntity.chat_id,
    ModelRequestUsageEntity.source,
    ModelRequestUsageEntity.backend,
    ModelRequestUsageEntity.model,
    ModelRequestUsageEntity.provider,
    ModelRequestUsageEntity.input_tokens,
    ModelRequestUsageEntity.cache_read_tokens,
    ModelRequestUsageEntity.cache_write_tokens,
)


def list_provider_columns(user_id: str, start: datetime | None = None,
                          end: datetime | None = None,
                          chat_id: str | None = None) -> list:
    """Bounded column rows for read-time provider aggregation (todo 4758).

    `start` / `end` are optional so one chat can be read across the whole
    retention window; every windowed caller passes both.
    """
    with get_db() as session:
        query = select(*_PROVIDER_COLUMNS).where(
            ModelRequestUsageEntity.user_id == user_id,
        )
        if start is not None:
            query = query.where(ModelRequestUsageEntity.occurred_at >= start)
        if end is not None:
            query = query.where(ModelRequestUsageEntity.occurred_at < end)
        if chat_id:
            query = query.where(ModelRequestUsageEntity.chat_id == chat_id)
        return [tuple(row) for row in session.execute(query).all()]
