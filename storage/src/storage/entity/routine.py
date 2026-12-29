from sqlalchemy import Column, Integer, String, Text, Boolean, ForeignKey, UniqueConstraint, CheckConstraint, JSON, text, SmallInteger
from sqlalchemy.dialects.postgresql import JSONB
from .base import Base, BaseEntity


class RoutineEntity(Base, BaseEntity):
    __tablename__ = "routine"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    routine_id = Column(String, nullable=False)

    # identity
    name = Column(String, nullable=False)
    description = Column(Text, nullable=True)

    # schedule (cron expression, evaluated in Y_AGENT_TIMEZONE)
    schedule = Column(String, nullable=False)

    # action — 'chat' (default, dispatches routine.message) or 'vm_command'
    # (runs routine.command argv on routine.vm_name via the host contract)
    action = Column(String, nullable=False, server_default=text("'chat'"))
    target_topic = Column(String, nullable=True)
    target_role = Column(String, nullable=True)
    target_skill = Column(String, nullable=True)
    message = Column(Text, nullable=False)
    work_dir = Column(String, nullable=True)
    bot_name = Column(String, nullable=True)

    # vm_command payload — argv list (never a shell string; see run_vm_command)
    command = Column(JSON().with_variant(JSONB, "postgresql"), nullable=True)
    vm_name = Column(String, nullable=True)
    # FALSE means the routine only runs while the node is already awake; a
    # stopped node is skipped instead of started (todo 4754).
    wake_vm = Column(Boolean, nullable=False, server_default=text("true"), default=True)

    # pre-fire guard — dotted path to a (user_id: int) -> bool callable
    guard = Column(String, nullable=True)

    # state
    enabled = Column(Boolean, nullable=False, server_default=text("true"))
    last_run_at = Column(String, nullable=True)
    last_run_status = Column(String, nullable=True)
    last_chat_id = Column(String, nullable=True)
    enc_version = Column(SmallInteger, nullable=False, server_default="0", default=0)

    __table_args__ = (
        UniqueConstraint("user_id", "routine_id"),
        CheckConstraint("target_role IN ('manager', 'leader')", name="ck_routine_target_role"),
    )
