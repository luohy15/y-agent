"""Function-based calendar event repository using SQLAlchemy sessions."""

from typing import Dict, List, Optional
from storage.entity.calendar_event import CalendarEventEntity
from storage.entity.dto import CalendarEvent
from storage.database.base import get_db
from storage.util import apply_time_filter


def _entity_to_dto(entity: CalendarEventEntity) -> CalendarEvent:
    return CalendarEvent(
        event_id=entity.event_id,
        source_id=entity.source_id,
        summary=entity.summary,
        description=entity.description,
        start_time=entity.start_time,
        end_time=entity.end_time,
        timezone=entity.timezone or "UTC",
        all_day=entity.all_day,
        status=entity.status,
        source=entity.source,
        todo_id=entity.todo_id,
        deleted_at=entity.deleted_at,
        created_at=entity.created_at if entity.created_at else None,
        updated_at=entity.updated_at if entity.updated_at else None,
        created_at_unix=entity.created_at_unix if entity.created_at_unix else None,
        updated_at_unix=entity.updated_at_unix if entity.updated_at_unix else None,
    )


def list_events(
    user_id: int,
    source: Optional[str] = None,
    todo_id: Optional[str] = None,
    include_deleted: bool = False,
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
) -> List[CalendarEvent]:
    with get_db() as session:
        query = session.query(CalendarEventEntity).filter_by(user_id=user_id)
        if not include_deleted:
            query = query.filter(CalendarEventEntity.deleted_at.is_(None))
        if tag:
            from storage.entity.entity_tag import EntityTagEntity
            from storage.repository.entity_tag import family_tag_clause
            query = query.filter(CalendarEventEntity.event_id.in_(
                session.query(EntityTagEntity.entity_id).filter(
                EntityTagEntity.user_id == user_id,
                EntityTagEntity.entity_type == "calendar_event",
                family_tag_clause(session, user_id, tag),
            )
            ))
        query = apply_time_filter(query, CalendarEventEntity.start_time, on=on, from_=from_, to=to)
        query = apply_time_filter(query, CalendarEventEntity.created_at, on=created_on, from_=created_from, to=created_to)
        query = apply_time_filter(query, CalendarEventEntity.updated_at, on=updated_on, from_=updated_from, to=updated_to)
        if source:
            query = query.filter_by(source=source)
        if todo_id is not None:
            query = query.filter_by(todo_id=todo_id)
        query = query.order_by(CalendarEventEntity.start_time.asc())
        query = query.limit(limit)
        return [_entity_to_dto(row) for row in query.all()]


def get_event(user_id: int, event_id: str, include_deleted: bool = False) -> Optional[CalendarEvent]:
    with get_db() as session:
        query = session.query(CalendarEventEntity).filter_by(user_id=user_id, event_id=event_id)
        if not include_deleted:
            query = query.filter(CalendarEventEntity.deleted_at.is_(None))
        row = query.first()
        return _entity_to_dto(row) if row else None


def get_events_by_ids(
    user_id: int,
    event_ids: List[str],
    include_deleted: bool = False,
) -> List[CalendarEvent]:
    """Owner-scoped IN lookup for tag hydration."""
    if not event_ids:
        return []
    with get_db() as session:
        query = session.query(CalendarEventEntity).filter(
            CalendarEventEntity.user_id == user_id,
            CalendarEventEntity.event_id.in_(event_ids),
        )
        if not include_deleted:
            query = query.filter(CalendarEventEntity.deleted_at.is_(None))
        return [_entity_to_dto(row) for row in query.all()]


def find_tag_rows_by_ids(
    user_id: int,
    event_ids: List[str],
    include_deleted: bool = True,
) -> Dict[str, Dict]:
    """Owner-scoped batch tag hydration (v65): calendar row fields."""
    if not event_ids:
        return {}
    with get_db() as session:
        query = session.query(CalendarEventEntity).filter(
            CalendarEventEntity.user_id == user_id,
            CalendarEventEntity.event_id.in_(event_ids),
        )
        if not include_deleted:
            query = query.filter(CalendarEventEntity.deleted_at.is_(None))
        return {
            event.event_id: {
                "id": event.event_id,
                "title": event.summary or "",
                "start_time": event.start_time,
                "end_time": event.end_time,
                "all_day": bool(event.all_day),
                "source": event.source,
                "timezone": event.timezone or "UTC",
            }
            for event in query.all()
        }


def save_event(user_id: int, event: CalendarEvent) -> CalendarEvent:
    with get_db() as session:
        entity = session.query(CalendarEventEntity).filter_by(user_id=user_id, event_id=event.event_id).first()
        fields = dict(
            source_id=event.source_id,
            summary=event.summary,
            description=event.description,
            start_time=event.start_time,
            end_time=event.end_time,
            timezone=event.timezone or "UTC",
            all_day=event.all_day,
            status=event.status,
            source=event.source,
            todo_id=event.todo_id,
            deleted_at=event.deleted_at,
        )
        if entity:
            for k, v in fields.items():
                setattr(entity, k, v)
        else:
            entity = CalendarEventEntity(user_id=user_id, event_id=event.event_id, **fields)
            session.add(entity)
        session.flush()
        return _entity_to_dto(entity)


def list_deleted_events(user_id: int, limit: int = 50) -> List[CalendarEvent]:
    with get_db() as session:
        query = (
            session.query(CalendarEventEntity)
            .filter_by(user_id=user_id)
            .filter(CalendarEventEntity.deleted_at.isnot(None))
            .order_by(CalendarEventEntity.deleted_at.desc())
            .limit(limit)
        )
        return [_entity_to_dto(row) for row in query.all()]
