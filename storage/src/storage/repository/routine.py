"""Function-based routine repository using SQLAlchemy sessions."""

from typing import Dict, List, Optional
from storage.entity.routine import RoutineEntity
from storage.dto.routine import Routine
from storage.role import legacy_topic_to_role
from storage.database.base import get_db
from storage.util import apply_time_filter


def _entity_to_dto(entity: RoutineEntity) -> Routine:
    return Routine(
        routine_id=entity.routine_id,
        name=entity.name,
        schedule=entity.schedule,
        message=entity.message,
        description=entity.description,
        target_topic=entity.target_topic,
        target_role=entity.target_role or legacy_topic_to_role(entity.target_topic),
        target_skill=entity.target_skill,
        work_dir=entity.work_dir,
        bot_name=entity.bot_name,
        guard=entity.guard,
        enabled=bool(entity.enabled),
        action=entity.action,
        command=entity.command,
        vm_name=entity.vm_name,
        wake_vm=True if entity.wake_vm is None else bool(entity.wake_vm),
        last_run_at=entity.last_run_at,
        last_run_status=entity.last_run_status,
        last_chat_id=entity.last_chat_id,
        created_at=entity.created_at if entity.created_at else None,
        updated_at=entity.updated_at if entity.updated_at else None,
        created_at_unix=entity.created_at_unix if entity.created_at_unix else None,
        updated_at_unix=entity.updated_at_unix if entity.updated_at_unix else None,
    )


def list_routines(
    user_id: int,
    enabled: Optional[bool] = None,
    limit: int = 50,
    tag: Optional[str] = None,
    on: Optional[str] = None,
    from_: Optional[str] = None,
    to: Optional[str] = None,
    created_on: Optional[str] = None,
    created_from: Optional[str] = None,
    created_to: Optional[str] = None,
    updated_on: Optional[str] = None,
    updated_from: Optional[str] = None,
    updated_to: Optional[str] = None,
) -> List[Routine]:
    with get_db() as session:
        query = session.query(RoutineEntity).filter_by(user_id=user_id)
        if enabled is not None:
            query = query.filter_by(enabled=enabled)
        if tag:
            from storage.entity.entity_tag import EntityTagEntity
            from storage.repository.entity_tag import family_tag_clause
            query = query.filter(RoutineEntity.routine_id.in_(
                session.query(EntityTagEntity.entity_id).filter(
                EntityTagEntity.user_id == user_id,
                EntityTagEntity.entity_type == "routine",
                family_tag_clause(session, user_id, tag),
            )
            ))
        query = apply_time_filter(query, RoutineEntity.last_run_at, on=on, from_=from_, to=to)
        query = apply_time_filter(query, RoutineEntity.created_at, on=created_on, from_=created_from, to=created_to)
        query = apply_time_filter(query, RoutineEntity.updated_at, on=updated_on, from_=updated_from, to=updated_to)
        query = query.order_by(RoutineEntity.created_at_unix.asc())
        query = query.limit(limit)
        return [_entity_to_dto(row) for row in query.all()]


def get_routine(user_id: int, routine_id: str) -> Optional[Routine]:
    with get_db() as session:
        row = session.query(RoutineEntity).filter_by(user_id=user_id, routine_id=routine_id).first()
        return _entity_to_dto(row) if row else None


def get_routines_by_ids(user_id: int, routine_ids: List[str]) -> List[Routine]:
    """Owner-scoped IN lookup for tag hydration."""
    if not routine_ids:
        return []
    with get_db() as session:
        rows = (
            session.query(RoutineEntity)
            .filter(
                RoutineEntity.user_id == user_id,
                RoutineEntity.routine_id.in_(routine_ids),
            )
            .all()
        )
        return [_entity_to_dto(row) for row in rows]


def find_tag_rows_by_ids(user_id: int, routine_ids: List[str]) -> Dict[str, Dict]:
    """Owner-scoped batch tag hydration (v65): routine row fields."""
    if not routine_ids:
        return {}
    with get_db() as session:
        rows = (
            session.query(RoutineEntity)
            .filter(
                RoutineEntity.user_id == user_id,
                RoutineEntity.routine_id.in_(routine_ids),
            )
            .all()
        )
        return {
            row.routine_id: {
                "id": row.routine_id,
                "title": row.name or "",
                "enabled": bool(row.enabled),
                "last_run_status": row.last_run_status,
                "last_run_at": row.last_run_at,
            }
            for row in rows
        }


def save_routine(user_id: int, routine: Routine) -> Routine:
    with get_db() as session:
        entity = session.query(RoutineEntity).filter_by(user_id=user_id, routine_id=routine.routine_id).first()
        fields = dict(
            name=routine.name,
            description=routine.description,
            schedule=routine.schedule,
            target_role=routine.target_role,
            target_topic=routine.target_role or (
                routine.target_topic if legacy_topic_to_role(routine.target_topic) is None else None),
            target_skill=routine.target_skill,
            message=routine.message,
            work_dir=routine.work_dir,
            bot_name=routine.bot_name,
            guard=routine.guard,
            enabled=routine.enabled,
            action=routine.action,
            command=routine.command,
            vm_name=routine.vm_name,
            wake_vm=routine.wake_vm,
            last_run_at=routine.last_run_at,
            last_run_status=routine.last_run_status,
            last_chat_id=routine.last_chat_id,
        )
        if entity:
            for k, v in fields.items():
                setattr(entity, k, v)
        else:
            entity = RoutineEntity(user_id=user_id, routine_id=routine.routine_id, **fields)
            session.add(entity)
        session.flush()
        return _entity_to_dto(entity)


def delete_routine(user_id: int, routine_id: str) -> bool:
    with get_db() as session:
        count = session.query(RoutineEntity).filter_by(user_id=user_id, routine_id=routine_id).delete()
        return count > 0


def list_enabled_routines() -> List[dict]:
    """Return all enabled routines across all users.

    Returns list of dicts with the routine DTO and user_id (internal). The caller
    decides which are due via croniter — schedule eval lives in the service layer
    so the repo stays free of cron logic.
    """
    with get_db() as session:
        rows = (
            session.query(RoutineEntity)
            .filter_by(enabled=True)
            .all()
        )
        return [
            {"user_id": row.user_id, "routine": _entity_to_dto(row)}
            for row in rows
        ]
