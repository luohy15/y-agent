from sqlalchemy import BigInteger, CheckConstraint, Column, Index, Integer, JSON, String, Text
from sqlalchemy.dialects.postgresql import JSONB

from storage.util import get_unix_timestamp, get_utc_iso8601_timestamp
from .base import Base


class NodeLifecycleAuditEntity(Base):
    """Append-only node lifecycle audit event (todo 5124 S6).

    The service and repository expose insert and read only: there is no update
    or delete path. ``resource_ids`` holds stable AWS / registry identifiers
    (never keys, tokens or credentials); ``actor`` is the caller identity
    string and ``user_id`` is the node owner's internal user id.
    """

    __tablename__ = "node_lifecycle_audit"

    id = Column(Integer, primary_key=True, autoincrement=True)
    actor = Column(String, nullable=False)
    user_id = Column(Integer, nullable=False)
    node = Column(String, nullable=False, default="default")
    action = Column(String, nullable=False)
    resource_ids = Column(JSON().with_variant(JSONB, "postgresql"), nullable=False, default=dict)
    template_version = Column(String, nullable=True)
    result = Column(String, nullable=False)
    detail = Column(Text, nullable=True)
    created_at = Column(String, default=get_utc_iso8601_timestamp, nullable=False)
    created_at_unix = Column(BigInteger, default=get_unix_timestamp, nullable=False)

    __table_args__ = (
        CheckConstraint("length(actor) > 0", name="ck_node_lifecycle_audit_actor"),
        CheckConstraint("length(node) > 0", name="ck_node_lifecycle_audit_node"),
        CheckConstraint("length(action) > 0", name="ck_node_lifecycle_audit_action"),
        CheckConstraint("length(result) > 0", name="ck_node_lifecycle_audit_result"),
        Index("ix_node_lifecycle_audit_user_at", "user_id", "created_at_unix"),
        Index("ix_node_lifecycle_audit_action_at", "action", "created_at_unix"),
    )
