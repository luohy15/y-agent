from datetime import datetime, timezone

from sqlalchemy import BigInteger, Column, DateTime, Integer, Numeric, String

from .base import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class ModelRequestUsageEntity(Base):
    """One durable row per measured LLM request (todo 4570).

    Append-only. `(source, request_id)` is unique so a repeated ingest is a
    no-op, never an overwrite. `user_id` / `chat_id` are the public string ids
    (not the integer PK), so a row stays meaningful after an account row is
    gone. Counters are NULL when the source did not measure them; a NULL is
    never a zero. `cost_basis` is real | estimated | unknown. `duration_ms`
    carries a locally derived per-request duration when the source can derive
    it (todo 4577); mutable labels such as the bot name and tier are not
    stored, and remain joinable through `chat_id`.
    """

    __tablename__ = "model_request_usage"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(String, nullable=False)
    occurred_at = Column(DateTime(timezone=True), nullable=False)
    recorded_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    source = Column(String, nullable=False)
    basis = Column(String, nullable=False)
    backend = Column(String, nullable=True)
    model = Column(String, nullable=False)
    request_id = Column(String, nullable=False)
    chat_id = Column(String, nullable=True)
    input_tokens = Column(BigInteger, nullable=True)
    output_tokens = Column(BigInteger, nullable=True)
    cache_read_tokens = Column(BigInteger, nullable=True)
    cache_write_tokens = Column(BigInteger, nullable=True)
    duration_ms = Column(Integer, nullable=True)
    cost_usd = Column(Numeric(20, 10), nullable=True)
    cost_basis = Column(String, nullable=True)
    # Upstream provider observed on the request itself (todo 4758): the
    # OpenRouter endpoint tag when the response metadata carried one, else the
    # provider name. NULL when the source cannot observe a provider (every
    # non-dsh path, and a dsh turn whose response had no metadata).
    provider = Column(String, nullable=True)
