from sqlalchemy import Column, Integer, String, Boolean, ForeignKey, UniqueConstraint, JSON, text, SmallInteger
from sqlalchemy.dialects.postgresql import JSONB
from .base import Base, BaseEntity


class VmConfigEntity(Base, BaseEntity):
    __tablename__ = "vm_config"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    name = Column(String, nullable=False, default="default")
    api_token = Column(String, nullable=False, default="")
    vm_name = Column(String, nullable=False, default="")
    work_dir = Column(String, nullable=False, default="")
    ec2_instance_id = Column(String, nullable=False, default="")
    ec2_region = Column(String, nullable=False, default="")
    last_up = Column(Integer, nullable=True)
    last_active_at = Column(Integer, nullable=True)
    # Execution-node metadata (todo 4204). A NULL platform means linux. Every
    # row is a node in the registry; `default` is the orchestrator and the SSH
    # jump anchor. `namespace` is a retired legacy display label kept nullable
    # for existing rows and old clients; it no longer selects published files
    # (todo 4836).
    platform = Column(String, nullable=True)
    namespace = Column(String, nullable=True)
    enabled = Column(Boolean, nullable=False, server_default=text("true"), default=True)
    # NULL means relay: the worker injects the bot's relay env. `subscription`
    # strips that env so the node uses its own Claude login (todo 4224).
    auth_mode = Column(String, nullable=True)
    # argv list run over SSH by the idle-stop sweep with the node's own login.
    # Exit 0 means the host has no work of its own; anything else blocks
    # hibernation (todo 4754).
    idle_guard = Column(JSON().with_variant(JSONB, "postgresql"), nullable=True)
    enc_version = Column(SmallInteger, nullable=False, server_default="0", default=0)
    # NOTE: the live table still has a `finance_config` jsonb column (NOT NULL
    # DEFAULT '{}'). It is finance domain data that moved to the module-owned
    # `finance_config` table (todo 3020, D8); the expand/contract DROP is the
    # commented last step of modules/finance/migration/001_finance_config.sql.

    __table_args__ = (
        UniqueConstraint("user_id", "name"),
    )
