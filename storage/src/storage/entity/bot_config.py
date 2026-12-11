from sqlalchemy import Column, Boolean, Float, Integer, String, Text, ForeignKey, UniqueConstraint, JSON, SmallInteger
from .base import Base, BaseEntity


class BotConfigEntity(Base, BaseEntity):
    __tablename__ = "bot_config"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    name = Column(String, nullable=False)
    base_url = Column(String, nullable=False, default="")
    api_key = Column(String, nullable=False, default="")
    api_type = Column(String, nullable=True)
    backend = Column(String, nullable=True)
    backends = Column(JSON, nullable=True)
    # In-process provider routing (todo 4727); encrypted with api_key/backends.
    routes = Column(JSON, nullable=True)
    model = Column(String, nullable=False, default="")
    description = Column(Text, nullable=True)
    openrouter_config = Column(JSON, nullable=True)
    prompts = Column(JSON, nullable=True)
    max_tokens = Column(Integer, nullable=True)
    resume_context_limit = Column(Integer, nullable=True)
    custom_api_path = Column(String, nullable=True)
    tier = Column(String, nullable=True)
    tiers = Column(JSON, nullable=True)
    type = Column(String, nullable=True)
    route_weight = Column(Float, nullable=True)
    subscription_tiers = Column(JSON, nullable=True)
    enabled = Column(Boolean, nullable=False, default=True)
    ref_bot_name = Column(String, nullable=True)
    sub_ref_bot_name = Column(String, nullable=True)
    effort_levels = Column(JSON, nullable=True)
    effort_evidence = Column(Text, nullable=True)
    effort_binding = Column(Text, nullable=True)
    enc_version = Column(SmallInteger, nullable=False, server_default="0", default=0)

    __table_args__ = (
        UniqueConstraint("user_id", "name"),
    )
