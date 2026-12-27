"""Function-based VM config repository using SQLAlchemy sessions."""

from typing import List, Optional
from storage.entity.vm_config import VmConfigEntity
from storage.entity.dto import VmConfig
from storage.database.base import get_db
from storage.entity.chat import ChatEntity


def _entity_to_dto(entity: VmConfigEntity) -> VmConfig:
    return VmConfig(
        id=entity.id,
        name=entity.name,
        api_token=entity.api_token,
        vm_name=entity.vm_name,
        work_dir=entity.work_dir,
        ec2_instance_id=entity.ec2_instance_id or "",
        ec2_region=entity.ec2_region or "",
        last_up=entity.last_up,
        last_active_at=entity.last_active_at,
        platform=entity.platform,
        namespace=entity.namespace,
        enabled=True if entity.enabled is None else bool(entity.enabled),
        auth_mode=entity.auth_mode,
        idle_guard=entity.idle_guard,
    )


def _dto_to_entity_fields(config: VmConfig) -> dict:
    return dict(
        name=config.name,
        api_token=config.api_token,
        vm_name=config.vm_name,
        work_dir=config.work_dir,
        ec2_instance_id=config.ec2_instance_id,
        ec2_region=config.ec2_region,
        last_up=config.last_up,
        platform=config.platform,
        namespace=config.namespace,
        enabled=config.enabled,
        auth_mode=config.auth_mode,
        idle_guard=config.idle_guard,
    )


def list_configs(user_id: int) -> List[VmConfig]:
    with get_db() as session:
        rows = session.query(VmConfigEntity).filter_by(user_id=user_id).all()
        return [_entity_to_dto(r) for r in rows]


def idle_snapshot():
    with get_db() as session:
        nodes = [(row.user_id, _entity_to_dto(row)) for row in session.query(VmConfigEntity)]
        active = session.query(ChatEntity.user_id, ChatEntity.execution_target).filter_by(status="running").all()
        return nodes, active


def touch_activity(ids, now):
    with get_db() as session:
        entity = VmConfigEntity
        session.query(entity).filter(entity.id.in_(ids),
                                     entity.last_active_at.is_(None) | (entity.last_active_at < now)
                                     ).update({entity.last_active_at: now}, synchronize_session=False)


def list_user_ids_with_config(name: str = "default") -> List[int]:
    """Internal user ids that own a VM config by this name, with no
    default-user fallback. Owner-scoped callers (todo 3226's usage-limit
    sweep) need the set of users who actually configured a VM, which
    per-user `get_config` lookups cannot answer without one query each.
    """
    with get_db() as session:
        rows = session.query(VmConfigEntity.user_id).filter_by(name=name).distinct().all()
        return [row[0] for row in rows]


def get_config(user_id: int, name: str = "default") -> Optional[VmConfig]:
    with get_db() as session:
        row = session.query(VmConfigEntity).filter_by(user_id=user_id, name=name).first()
        if row:
            return _entity_to_dto(row)
        return None


def get_ec2_instance_id(user_id: int, name: str = "default") -> Optional[str]:
    """Read the plaintext ``ec2_instance_id`` without loading the entity.

    Selecting only this plaintext column skips the ORM entity load hook that
    opens classified columns, so an execution node without the tenant master
    key can still bind requests to its own instance.
    """
    with get_db() as session:
        row = session.query(VmConfigEntity.ec2_instance_id).filter_by(
            user_id=user_id, name=name
        ).first()
        if row is None:
            return None
        return row[0] or ""


def set_config(user_id: int, config: VmConfig) -> VmConfig:
    with get_db() as session:
        entity = session.query(VmConfigEntity).filter_by(user_id=user_id, name=config.name).first()
        fields = _dto_to_entity_fields(config)
        if entity:
            for k, v in fields.items():
                setattr(entity, k, v)
        else:
            entity = VmConfigEntity(user_id=user_id, **fields)
            session.add(entity)
        session.flush()
        return config


def get_config_by_work_dir(user_id: int, work_dir: str) -> Optional[VmConfig]:
    """Match only the default node; other nodes may share its workspace path."""
    with get_db() as session:
        row = session.query(VmConfigEntity).filter_by(user_id=user_id, name="default", work_dir=work_dir).first()
        if row:
            return _entity_to_dto(row)
        return None


def set_enabled(user_id: int, name: str, enabled: bool) -> Optional[VmConfig]:
    with get_db() as session:
        row = session.query(VmConfigEntity).filter_by(user_id=user_id, name=name).first()
        if row is None:
            return None
        row.enabled = enabled
        session.flush()
        return _entity_to_dto(row)


def get_plain_config(user_id: int, name: str = "default") -> Optional[VmConfig]:
    """Read one node row without opening classified columns (no key needed).

    Lifecycle destroy and quota checks need only the plaintext registry
    metadata (instance id, region, address, enabled), never the encrypted
    ``api_token`` column.
    """
    with get_db() as session:
        row = session.query(
            VmConfigEntity.id,
            VmConfigEntity.name,
            VmConfigEntity.vm_name,
            VmConfigEntity.work_dir,
            VmConfigEntity.ec2_instance_id,
            VmConfigEntity.ec2_region,
            VmConfigEntity.platform,
            VmConfigEntity.enabled,
            VmConfigEntity.auth_mode,
        ).filter_by(user_id=user_id, name=name).first()
        if row is None:
            return None
        return VmConfig(
            id=row.id,
            name=row.name,
            api_token="",
            vm_name=row.vm_name or "",
            work_dir=row.work_dir or "",
            ec2_instance_id=row.ec2_instance_id or "",
            ec2_region=row.ec2_region or "",
            platform=row.platform,
            enabled=True if row.enabled is None else bool(row.enabled),
            auth_mode=row.auth_mode,
        )


def list_ec2_configs() -> List[tuple]:
    """Plaintext EC2 registry rows for quota checks: ``[(user_id, VmConfig)]``."""
    with get_db() as session:
        rows = (
            session.query(
                VmConfigEntity.user_id,
                VmConfigEntity.id,
                VmConfigEntity.name,
                VmConfigEntity.vm_name,
                VmConfigEntity.ec2_instance_id,
                VmConfigEntity.ec2_region,
                VmConfigEntity.enabled,
            )
            .filter(VmConfigEntity.ec2_instance_id != "")
            .filter(VmConfigEntity.ec2_instance_id.isnot(None))
            .all()
        )
        result = []
        for row in rows:
            config = VmConfig(
                id=row.id,
                name=row.name,
                api_token="",
                vm_name=row.vm_name or "",
                ec2_instance_id=row.ec2_instance_id or "",
                ec2_region=row.ec2_region or "",
                enabled=True if row.enabled is None else bool(row.enabled),
            )
            result.append((row.user_id, config))
        return result


def set_enabled_plaintext(user_id: int, name: str, enabled: bool) -> bool:
    """Toggle ``enabled`` without decrypting the row's classified columns."""
    with get_db() as session:
        count = (
            session.query(VmConfigEntity)
            .filter_by(user_id=user_id, name=name)
            .update({VmConfigEntity.enabled: enabled}, synchronize_session=False)
        )
        session.flush()
        return count > 0


def update_last_up(user_id: int, name: str, last_up: int) -> None:
    with get_db() as session:
        row = session.query(VmConfigEntity).filter_by(user_id=user_id, name=name).first()
        if row:
            row.last_up = last_up
            session.flush()


def update_last_up_by_id(config_id: int, last_up: int) -> None:
    with get_db() as session:
        row = session.query(VmConfigEntity).filter_by(id=config_id).first()
        if row:
            row.last_up = last_up
            session.flush()


def delete_config(user_id: int, name: str = "default") -> bool:
    with get_db() as session:
        count = session.query(VmConfigEntity).filter_by(user_id=user_id, name=name).delete()
        session.flush()
        return count > 0
