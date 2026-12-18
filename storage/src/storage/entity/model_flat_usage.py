from datetime import datetime, timezone

from sqlalchemy import BigInteger, Boolean, Column, Date, DateTime, Index, Numeric, String, UniqueConstraint

from .base import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class ModelFlatUsageEntity(Base):
    """One monthly billing snapshot per flat-fee source (todo 4891).

    A flat subscription has a fixed monthly fee, so the effective unit price is
    `monthly_fee_usd / total_tokens`: the more tokens used, the lower the price
    per token. Both the fee and the derived unit price are snapshotted because
    the fee is mutable config and the ledger is retained for only 180 days, so
    historical prices cannot be recomputed later. `period_start` is the first
    local calendar day of the period in the deployment timezone; the current
    month is recomputed on every sync (`finalized=false`) and a closed month is
    finalized from its stored fee snapshot. A zero-usage month has NULL unit
    price rather than a fabricated zero.
    """

    __tablename__ = "model_flat_usage"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(String, nullable=False)
    source = Column(String, nullable=False)
    period_start = Column(Date, nullable=False)
    monthly_fee_usd = Column(Numeric(20, 10), nullable=False)
    input_tokens = Column(BigInteger, nullable=False, default=0)
    output_tokens = Column(BigInteger, nullable=False, default=0)
    cache_read_tokens = Column(BigInteger, nullable=False, default=0)
    cache_write_tokens = Column(BigInteger, nullable=False, default=0)
    total_tokens = Column(BigInteger, nullable=False, default=0)
    unit_price_usd_per_token = Column(Numeric(24, 18), nullable=True)
    finalized = Column(Boolean, nullable=False, default=False)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_now)

    __table_args__ = (
        UniqueConstraint("user_id", "source", "period_start", name="uq_model_flat_usage"),
        Index("ix_model_flat_usage_user_period", "user_id", "period_start"),
    )
