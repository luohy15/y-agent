from sqlalchemy import Boolean, CheckConstraint, Column, Integer, String, ForeignKey, UniqueConstraint
from .base import Base, BaseEntity


class ModuleVersionEntity(Base, BaseEntity):
    """Immutable once inserted: only module.active_version_id / enabled ever change after a publish."""

    __tablename__ = "module_version"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    version_id = Column(String, nullable=False)
    module_id = Column(String, nullable=False, index=True)

    version_no = Column(Integer, nullable=False)
    ui_sha256 = Column(String, nullable=True)
    ui_storage_key = Column(String, nullable=True)
    api_sha256 = Column(String, nullable=True)
    api_storage_key = Column(String, nullable=True)
    label = Column(String, nullable=True)
    # Optional Simplified Chinese label from module.json `label_zhs` (todo 4653).
    # NULL on rows published before the field existed; the web shell falls back.
    label_zhs = Column(String, nullable=True)
    icon = Column(String, nullable=True)
    min_host_version = Column(Integer, nullable=False, default=1)
    min_backend_version = Column(Integer, nullable=True)
    dispatch_scope = Column(String(16), nullable=False, default="maintainer")
    ui_surfaces = Column(String(32), nullable=False, default="panel")
    # JSON list of module tag-carrier types. Empty for every version published
    # before todo 3838. Immutable with the rest of the row.
    tag_carriers = Column(String, nullable=False, default="[]")
    ui_public = Column(Boolean, nullable=False, default=False)
    source_digest = Column(String, nullable=True)
    built_at = Column(String, nullable=True)
    description = Column(String, nullable=True)
    trace_id = Column(String(64), nullable=True)
    # Exact origin/main SHA recorded at publish (todo 3886). Nullable: rows
    # published before the column existed have none. Shape is checked by the API.
    source_commit = Column(String(40), nullable=True)

    __table_args__ = (
        UniqueConstraint("user_id", "version_id"),
        UniqueConstraint("user_id", "module_id", "version_no"),
        CheckConstraint(
            "dispatch_scope IN ('maintainer', 'authenticated')",
            name="module_version_dispatch_scope_check",
        ),
    )
