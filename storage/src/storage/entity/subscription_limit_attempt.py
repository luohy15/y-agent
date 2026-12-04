from datetime import datetime, timezone

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint

from .base import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class SubscriptionLimitAttemptEntity(Base):
    """One subscription limit-window refresh attempt (todo 4570).

    A row exists for every attempt that actually ran. Success is `error IS
    NULL`; the former status column is derived, not stored. `attempted_at` is
    collection time and is never a substitute for a source `observed_at`.
    """

    __tablename__ = "subscription_limit_attempt"

    id = Column(Integer, primary_key=True, autoincrement=True)
    attempt_id = Column(String, nullable=False)
    user_id = Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False)
    attempted_at = Column(DateTime(timezone=True), nullable=False)
    trigger = Column(String, nullable=False)
    error = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)

    __table_args__ = (
        UniqueConstraint("attempt_id", name="uq_subscription_limit_attempt_id"),
        CheckConstraint(
            "trigger IN ('scheduled', 'manual')",
            name="ck_subscription_limit_attempt_trigger",
        ),
        Index("ix_subscription_limit_attempt_user_attempted", "user_id", "attempted_at"),
    )
