from sqlalchemy import Column, Float, ForeignKey, Integer, JSON, SmallInteger, String
from .base import Base, BaseEntity


class LinkCookieStateEntity(Base, BaseEntity):
    """Owner-shared Bilibili cookie cache plus the Mac watcher heartbeat."""

    __tablename__ = "link_cookie_state"

    user_id = Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), primary_key=True)
    cookies = Column(JSON, nullable=True)
    fetched_at_unix = Column(Float, nullable=True)
    expires_at_unix = Column(Float, nullable=True)
    watcher_last_seen_at_unix = Column(Float, nullable=True)
    enc_version = Column(SmallInteger, nullable=False, server_default="0", default=0)


class LinkCookieRequestEntity(Base, BaseEntity):
    """One API-mediated Mac cookie extraction request and its result."""

    __tablename__ = "link_cookie_request"

    request_id = Column(String, primary_key=True)
    user_id = Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    status = Column(String, nullable=False, default="pending", server_default="pending")
    error_code = Column(String, nullable=True)
    cookies = Column(JSON, nullable=True)
    earliest_expiry_unix = Column(Float, nullable=True)
    expires_at_unix = Column(Float, nullable=False)
    enc_version = Column(SmallInteger, nullable=False, server_default="0", default=0)
