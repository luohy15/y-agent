from datetime import datetime, timezone

from sqlalchemy import BigInteger, CheckConstraint, Column, DateTime, Float, Index, String, UniqueConstraint

from .base import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class ModelUsageWindowEntity(Base):
    """Merged hour/day LLM usage rollup (todo 4570, 5146).

    `grain` is `hour` or `day`; `window_start` is the local bucket start stored
    in UTC. `provider` is the routing provider (the former `source`); `backend`
    is the request backend (`''` for rows written before todo 5146 and for
    aggregates with no backend). One writer per provider. `cost_basis` is
    real | estimated | unknown. `all_tokens` is not stored; the payload
    computes it.
    """

    __tablename__ = "model_usage_window"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(String, nullable=False)
    grain = Column(String, nullable=False)
    window_start = Column(DateTime(timezone=True), nullable=False)
    provider = Column(String, nullable=False)
    backend = Column(String, nullable=False, default="")
    basis = Column(String, nullable=False)
    model = Column(String, nullable=False, default="*")
    input_tokens = Column(BigInteger, nullable=False, default=0)
    output_tokens = Column(BigInteger, nullable=False, default=0)
    cache_read_tokens = Column(BigInteger, nullable=False, default=0)
    cache_write_tokens = Column(BigInteger, nullable=False, default=0)
    requests = Column(BigInteger, nullable=False, default=0)
    duration_ms = Column(Float, nullable=True)
    throughput_tps = Column(Float, nullable=True)
    cost = Column(Float, nullable=False, default=0.0)
    cost_basis = Column(String, nullable=False, default="unknown")
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_now)

    __table_args__ = (
        UniqueConstraint(
            "user_id", "grain", "window_start", "provider", "model", "backend",
            name="uq_model_usage_window",
        ),
        CheckConstraint("grain IN ('hour', 'day')", name="ck_model_usage_window_grain"),
        Index("ix_model_usage_window_user_start", "user_id", "window_start"),
        Index("ix_model_usage_window_provider_start", "provider", "window_start"),
    )
