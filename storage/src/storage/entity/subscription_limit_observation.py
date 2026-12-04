from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)

from .base import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class SubscriptionLimitObservationEntity(Base):
    """One account-level or window-level observation inside an attempt (todo 4570).

    `window_kind` is NULL on the account-level row that carries state / plan /
    limit_reached / error; a window row carries used_percent / reset_at and its
    native `window_minutes`. `provider` is the vendor (openai / xai / google);
    `reader` is the collector (codex / grok / agy).
    """

    __tablename__ = "subscription_limit_observation"

    id = Column(Integer, primary_key=True, autoincrement=True)
    attempt_id = Column(
        String,
        ForeignKey("subscription_limit_attempt.attempt_id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id = Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False)
    provider = Column(String, nullable=False, default="")
    reader = Column(String, nullable=False, default="")
    account_key = Column(String, nullable=False, default="")
    account_name = Column(String, nullable=True)
    state = Column(String, nullable=False)
    error = Column(String, nullable=True)
    observed_at = Column(DateTime(timezone=True), nullable=True)
    window_kind = Column(String, nullable=True)
    window_minutes = Column(Integer, nullable=True)
    used_percent = Column(Float, nullable=True)
    reset_at = Column(DateTime(timezone=True), nullable=True)
    plan = Column(String, nullable=True)
    limit_reached = Column(Boolean, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)

    __table_args__ = (
        UniqueConstraint(
            "attempt_id", "provider", "reader", "account_key", "window_kind",
            name="uq_subscription_limit_observation",
        ),
        CheckConstraint(
            "state IN ('available', 'unavailable', 'reauth_required', 'missing')",
            name="ck_subscription_limit_observation_state",
        ),
        CheckConstraint(
            "window_kind IS NULL OR window_kind IN ("
            "'five_hour', 'one_week', 'billing_period', 'daily', 'monthly', 'custom')",
            name="ck_subscription_limit_observation_window_kind",
        ),
        Index("ix_subscription_limit_observation_attempt", "attempt_id"),
        Index("ix_subscription_limit_observation_user", "user_id"),
    )
