"""Function-based entity repository."""

from typing import Dict, List, Optional
from storage.entity.entity import EntityEntity
from storage.entity.entity_tag import EntityTagEntity
from storage.dto.entity import Entity
from storage.database.base import get_db
from storage.repository import entity_tag as tag_repo
from storage.util import apply_time_filter


def _entity_to_dto(row: EntityEntity) -> Entity:
    return Entity(
        entity_id=row.entity_id,
        name=row.name,
        type=row.type,
        front_matter=row.front_matter,
        created_at=row.created_at,
        updated_at=row.updated_at,
        created_at_unix=row.created_at_unix,
        updated_at_unix=row.updated_at_unix,
    )


def list_entities(
    user_id: int,
    limit: int = 50,
    offset: int = 0,
    type: Optional[str] = None,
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
) -> List[Entity]:
    with get_db() as session:
        q = session.query(EntityEntity).filter_by(user_id=user_id)
        if type:
            q = q.filter_by(type=type)
        if tag:
            tagged_ids = session.query(EntityTagEntity.entity_id).filter(
                EntityTagEntity.user_id == user_id,
                EntityTagEntity.entity_type == "entity",
                tag_repo.family_tag_clause(session, user_id, tag),
            )
            q = q.filter(EntityEntity.entity_id.in_(tagged_ids))
        q = apply_time_filter(q, EntityEntity.updated_at, on=on, from_=from_, to=to)
        q = apply_time_filter(q, EntityEntity.created_at, on=created_on, from_=created_from, to=created_to)
        q = apply_time_filter(q, EntityEntity.updated_at, on=updated_on, from_=updated_from, to=updated_to)
        rows = (
            q.order_by(EntityEntity.updated_at_unix.desc())
            .offset(offset)
            .limit(limit)
            .all()
        )
        return [_entity_to_dto(r) for r in rows]


def get_entity(user_id: int, entity_id: str) -> Optional[Entity]:
    with get_db() as session:
        row = session.query(EntityEntity).filter_by(user_id=user_id, entity_id=entity_id).first()
        if not row:
            return None
        return _entity_to_dto(row)


def get_entity_by_name_type(user_id: int, name: str, type: str) -> Optional[Entity]:
    with get_db() as session:
        row = session.query(EntityEntity).filter_by(user_id=user_id, name=name, type=type).first()
        if not row:
            return None
        return _entity_to_dto(row)


def get_entities_by_ids(user_id: int, entity_ids: List[str]) -> List[Entity]:
    if not entity_ids:
        return []
    with get_db() as session:
        rows = (
            session.query(EntityEntity)
            .filter(EntityEntity.user_id == user_id, EntityEntity.entity_id.in_(entity_ids))
            .all()
        )
        return [_entity_to_dto(r) for r in rows]


def find_tag_rows_by_ids(user_id: int, entity_ids: List[str]) -> Dict[str, Dict]:
    """Column-projected tag hydration (v65): {entity_id: {id, title, type}}."""
    if not entity_ids:
        return {}
    with get_db() as session:
        from storage.crypto.orm import open_projected
        rows = (
            session.query(
                EntityEntity.entity_id,
                EntityEntity.name,
                EntityEntity.enc_version,
                EntityEntity.type,
            )
            .filter(EntityEntity.user_id == user_id, EntityEntity.entity_id.in_(entity_ids))
            .all()
        )
        return {
            entity_id: {
                "id": entity_id,
                "title": open_projected(
                    session, user_id=user_id, table="entity", column="name", public_id=entity_id,
                    enc_version=enc_version, value=name,
                ),
                "type": entity_type,
            }
            for entity_id, name, enc_version, entity_type in rows
        }


def save_entity(user_id: int, entity: Entity) -> Entity:
    """Upsert an entity by user_id + entity_id."""
    with get_db() as session:
        if entity.front_matter is not None:
            tags = tag_repo.require_known_tags(session, user_id, entity.front_matter.get("tags"))
            entity.front_matter = {**entity.front_matter, "tags": tags}
            tag_repo.sync_tags_locked(session, user_id, "entity", entity.entity_id, tags)
        row = session.query(EntityEntity).filter_by(user_id=user_id, entity_id=entity.entity_id).first()
        if row:
            row.name = entity.name
            row.type = entity.type
            if entity.front_matter is not None:
                row.front_matter = entity.front_matter
            session.flush()
            return _entity_to_dto(row)
        else:
            row = EntityEntity(
                user_id=user_id,
                entity_id=entity.entity_id,
                name=entity.name,
                type=entity.type,
                front_matter=entity.front_matter,
            )
            session.add(row)
            session.flush()
            return _entity_to_dto(row)


def delete_entity(user_id: int, entity_id: str) -> bool:
    with get_db() as session:
        row = session.query(EntityEntity).filter_by(user_id=user_id, entity_id=entity_id).first()
        if not row:
            return False
        session.delete(row)
        return True
