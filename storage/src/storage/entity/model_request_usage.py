from datetime import datetime, timezone

from sqlalchemy import BigInteger, Column, DateTime, Index, Integer, Numeric, String, UniqueConstraint

from .base import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class ModelRequestUsageEntity(Base):
    """One durable row per measured LLM request (todo 4570, 5146).

    Append-only. `(user_id, request_id)` is unique so a repeated ingest is a
    no-op, never an overwrite. `user_id` / `chat_id` are the public string ids
    (not the integer PK), so a row stays meaningful after an account row is
    gone. `provider` is the routing provider (the former `source`); the
    observed upstream provider stays on the optional `upstream_provider`
    diagnostic column. Counters are NULL when the source did not measure them;
    a NULL is never a zero. `cost_basis` is real | estimated | unknown.
    `effort` is the transcript record's applied effort for claude_code rows and
    NULL elsewhere; `session_id` is the backend session/thread id (NULL for
    inline calls).
    """

    __tablename__ = "model_request_usage"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(String, nullable=False)
    occurred_at = Column(DateTime(timezone=True), nullable=False)
    recorded_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    provider = Column(String, nullable=False)
    basis = Column(String, nullable=False)
    backend = Column(String, nullable=True)
    model = Column(String, nullable=False)
    request_id = Column(String, nullable=False)
    chat_id = Column(String, nullable=True)
    session_id = Column(String, nullable=True)
    input_tokens = Column(BigInteger, nullable=True)
    output_tokens = Column(BigInteger, nullable=True)
    cache_read_tokens = Column(BigInteger, nullable=True)
    cache_write_tokens = Column(BigInteger, nullable=True)
    duration_ms = Column(Integer, nullable=True)
    cost_usd = Column(Numeric(20, 10), nullable=True)
    cost_basis = Column(String, nullable=True)
    effort = Column(String, nullable=True)
    # Upstream provider observed on the request itself (todo 4758, renamed in
    # todo 5146): the OpenRouter endpoint tag when the response metadata
    # carried one, else the provider name. NULL when unobserved.
    upstream_provider = Column(String, nullable=True)

    __table_args__ = (
        UniqueConstraint("user_id", "request_id", name="uq_model_request_usage_user_request"),
        Index("ix_model_request_usage_user_occurred", "user_id", "occurred_at"),
        Index("ix_model_request_usage_user_provider_occurred", "user_id", "provider", "occurred_at"),
        Index("ix_model_request_usage_user_chat_session_occurred", "user_id", "chat_id", "session_id", "occurred_at"),
        Index("ix_model_request_usage_user_chat_occurred", "user_id", "chat_id", "occurred_at"),
        Index("ix_model_request_usage_model_occurred", "model", "occurred_at"),
    )
