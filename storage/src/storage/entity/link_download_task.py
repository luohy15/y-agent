from sqlalchemy import Column, Integer, String, Text, ForeignKey, JSON, SmallInteger

from storage.entity.base import Base, BaseEntity


class LinkDownloadTaskEntity(Base, BaseEntity):
    """Current download task row per link-level or activity-level unit."""

    __tablename__ = "link_download_task"

    task_id = Column(String, primary_key=True)
    user_id = Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    link_id = Column(String, nullable=False)
    activity_id = Column(String, nullable=True)
    url = Column(Text, nullable=False)
    title = Column(Text, nullable=True)
    source = Column(String, nullable=False, default="manual", server_default="manual")
    source_feed_id = Column(String, nullable=True)
    status = Column(String, nullable=False, default="queued", server_default="queued")
    error_code = Column(String, nullable=True)
    error_message = Column(Text, nullable=True)
    options = Column(JSON, nullable=True)
    attempts = Column(Integer, nullable=False, default=1, server_default="1")
    started_at = Column(String, nullable=True)
    finished_at = Column(String, nullable=True)
    enc_version = Column(SmallInteger, nullable=False, server_default="0", default=0)
