from sqlalchemy import BigInteger, Column, ForeignKey, Index, Integer, SmallInteger, String, Text

from storage.entity.base import Base, BaseEntity


class GatewayDeliveryEntity(Base, BaseEntity):
    """Durable record of every gateway delivery attempt and its terminal outcome."""

    __tablename__ = "gateway_delivery"

    delivery_id = Column(String, primary_key=True)
    user_id = Column(Integer, ForeignKey("user.id"), nullable=False)
    recipient = Column(String)
    channel = Column(String)
    preferred_channel = Column(String)
    message_type = Column(String, nullable=False)
    content_sha256 = Column(String, nullable=False)
    content_preview = Column(Text)
    content_length = Column(Integer, nullable=False, default=0, server_default="0")
    chunk_count = Column(Integer, nullable=False, default=0, server_default="0")
    status = Column(String, nullable=False)
    provider_code = Column(String)
    failure_reason = Column(String)
    retry_count = Column(Integer, nullable=False, default=0, server_default="0")
    sent_at_unix = Column(BigInteger, nullable=False)
    delivered_at_unix = Column(BigInteger)
    enc_version = Column(SmallInteger, nullable=False, server_default="0")


Index(
    "ix_gateway_delivery_user_sent",
    GatewayDeliveryEntity.__table__.c.user_id,
    GatewayDeliveryEntity.__table__.c.sent_at_unix.desc(),
)
Index(
    "ix_gateway_delivery_user_status_sent",
    GatewayDeliveryEntity.__table__.c.user_id,
    GatewayDeliveryEntity.__table__.c.status,
    GatewayDeliveryEntity.__table__.c.sent_at_unix.desc(),
)
