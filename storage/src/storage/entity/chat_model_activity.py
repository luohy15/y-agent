from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)

from .base import Base, BaseEntity


class ChatModelActivityEntity(Base, BaseEntity):
    """Per-chat, per-session usage activity (todo 5146).

    Request-level aggregates (`requests`, token counters, `missing_*`,
    `duration_ms`) are recomputed from the request ledger for one session, so
    they stay idempotent across transcript uploads. Turn/latest/cumulative
    fields are written by closeout/inline completion and never overwritten by
    the request aggregate write. `latest_*` is the latest observed
    non-cumulative request of the session; the chat-level token window reads
    the row with the newest `latest_observed_at`. `cumulative_*` is the
    session's running total (codex/agy use the provider thread total).
    """

    __tablename__ = "chat_model_activity"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    chat_id = Column(String, nullable=False)
    session_id = Column(String, nullable=False, default="")
    turns = Column(Integer, nullable=False, default=0)
    requests = Column(Integer, nullable=False, default=0)
    requests_with_prompt = Column(Integer, nullable=False, default=0)
    input_tokens = Column(BigInteger, nullable=False, default=0)
    output_tokens = Column(BigInteger, nullable=False, default=0)
    cache_read_tokens = Column(BigInteger, nullable=False, default=0)
    cache_write_tokens = Column(BigInteger, nullable=False, default=0)
    missing_input_tokens = Column(Integer, nullable=False, default=0)
    missing_output_tokens = Column(Integer, nullable=False, default=0)
    missing_cache_read_tokens = Column(Integer, nullable=False, default=0)
    missing_cache_write_tokens = Column(Integer, nullable=False, default=0)
    duration_ms = Column(BigInteger, nullable=False, default=0)
    startup_prompt_tokens = Column(BigInteger, nullable=True)
    peak_prompt_tokens = Column(BigInteger, nullable=True)
    latest_input_tokens = Column(BigInteger, nullable=True)
    latest_output_tokens = Column(BigInteger, nullable=True)
    latest_cache_read_tokens = Column(BigInteger, nullable=True)
    latest_cache_write_tokens = Column(BigInteger, nullable=True)
    latest_observed_at = Column(DateTime(timezone=True), nullable=True)
    latest_request_id = Column(String, nullable=True)
    cumulative_input_tokens = Column(BigInteger, nullable=True)
    cumulative_output_tokens = Column(BigInteger, nullable=True)
    cumulative_cache_read_tokens = Column(BigInteger, nullable=True)
    cumulative_cache_write_tokens = Column(BigInteger, nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "user_id", "chat_id", "session_id",
            name="uq_chat_model_activity_session",
        ),
        Index("ix_chat_model_activity_user_chat_latest", "user_id", "chat_id", "latest_observed_at"),
        Index("ix_chat_model_activity_user_chat", "user_id", "chat_id"),
    )
