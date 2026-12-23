"""Monthly flat-subscription snapshots repository (todo 4891)."""

from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from storage.database.base import get_db
from storage.entity.model_flat_usage import ModelFlatUsageEntity

_UPDATE_FIELDS = (
    "monthly_fee_usd",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "total_tokens",
    "unit_price_usd_per_token",
    "finalized",
    "updated_at",
)


def upsert_row(user_id: str, row: dict, updated_at: datetime) -> None:
    with get_db() as session:
        dialect = session.get_bind().dialect.name
        insert = pg_insert if dialect == "postgresql" else sqlite_insert
        stmt = insert(ModelFlatUsageEntity).values(
            user_id=user_id,
            source=row["source"],
            period_start=row["period_start"],
            monthly_fee_usd=row["monthly_fee_usd"],
            input_tokens=int(row.get("input_tokens") or 0),
            output_tokens=int(row.get("output_tokens") or 0),
            cache_read_tokens=int(row.get("cache_read_tokens") or 0),
            cache_write_tokens=int(row.get("cache_write_tokens") or 0),
            total_tokens=int(row.get("total_tokens") or 0),
            unit_price_usd_per_token=row.get("unit_price_usd_per_token"),
            finalized=bool(row.get("finalized")),
            updated_at=updated_at,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["user_id", "source", "period_start"],
            set_={name: getattr(stmt.excluded, name) for name in _UPDATE_FIELDS},
        )
        session.execute(stmt)
        session.flush()


def get_one(user_id: str, source: str, period_start: date) -> ModelFlatUsageEntity | None:
    with get_db() as session:
        row = session.execute(
            select(ModelFlatUsageEntity).where(
                ModelFlatUsageEntity.user_id == user_id,
                ModelFlatUsageEntity.source == source,
                ModelFlatUsageEntity.period_start == period_start,
            )
        ).scalar_one_or_none()
        if row is not None:
            session.expunge(row)
        return row


def list_before(user_id: str, source: str | list[str], before: date,
                finalized: bool | None = None) -> list[ModelFlatUsageEntity]:
    with get_db() as session:
        query = select(ModelFlatUsageEntity).where(
            ModelFlatUsageEntity.user_id == user_id,
            ModelFlatUsageEntity.period_start < before,
        )
        if isinstance(source, str):
            query = query.where(ModelFlatUsageEntity.source == source)
        else:
            query = query.where(ModelFlatUsageEntity.source.in_(list(source)))
        if finalized is not None:
            query = query.where(ModelFlatUsageEntity.finalized == finalized)
        rows = session.execute(
            query.order_by(ModelFlatUsageEntity.period_start.asc())
        ).scalars().all()
        session.expunge_all()
        return list(rows)


def list_for(user_id: str, source: str | None = None,
             period_start: date | None = None) -> list[ModelFlatUsageEntity]:
    with get_db() as session:
        query = select(ModelFlatUsageEntity).where(
            ModelFlatUsageEntity.user_id == user_id,
        )
        if source:
            query = query.where(ModelFlatUsageEntity.source == source)
        if period_start is not None:
            query = query.where(ModelFlatUsageEntity.period_start == period_start)
        rows = session.execute(
            query.order_by(
                ModelFlatUsageEntity.period_start.desc(),
                ModelFlatUsageEntity.source.asc(),
            )
        ).scalars().all()
        session.expunge_all()
        return list(rows)
