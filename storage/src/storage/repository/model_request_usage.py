"""Append-only request-detail ledger repository (todo 4570).

A repeat ingest of `(source, request_id)` is a no-op: `ON CONFLICT DO
NOTHING`, never an overwrite. Reads are bounded by the caller's window.
"""

from datetime import datetime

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
