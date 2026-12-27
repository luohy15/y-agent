"""Append-only node lifecycle audit repository (todo 5124 S6).

Insert and read only: this module intentionally exposes no update or delete
function so lifecycle history cannot be rewritten through the application.
"""

from typing import Dict, List, Optional

from storage.database.base import get_db
from storage.entity.node_lifecycle_audit import NodeLifecycleAuditEntity


def _entity_to_dict(entity: NodeLifecycleAuditEntity) -> Dict:
    return {
        "id": entity.id,
        "actor": entity.actor,
        "user_id": entity.user_id,
        "node": entity.node,
        "action": entity.action,
        "resource_ids": entity.resource_ids or {},
        "template_version": entity.template_version,
        "result": entity.result,
        "detail": entity.detail,
        "created_at": entity.created_at,
        "created_at_unix": entity.created_at_unix,
    }


def insert_event(
    *,
    actor: str,
    user_id: int,
    node: str,
    action: str,
    result: str,
    resource_ids: Optional[Dict] = None,
    template_version: Optional[str] = None,
    detail: Optional[str] = None,
) -> Dict:
    with get_db() as session:
        entity = NodeLifecycleAuditEntity(
            actor=actor,
            user_id=user_id,
            node=node,
            action=action,
            result=result,
            resource_ids=resource_ids or {},
            template_version=template_version,
            detail=detail,
        )
        session.add(entity)
        session.flush()
        return _entity_to_dict(entity)


def list_events(
    *,
    user_id: Optional[int] = None,
    node: Optional[str] = None,
    action: Optional[str] = None,
    limit: int = 100,
) -> List[Dict]:
    with get_db() as session:
        query = session.query(NodeLifecycleAuditEntity)
        if user_id is not None:
            query = query.filter(NodeLifecycleAuditEntity.user_id == user_id)
        if node:
            query = query.filter(NodeLifecycleAuditEntity.node == node)
        if action:
            query = query.filter(NodeLifecycleAuditEntity.action == action)
        rows = (
            query.order_by(
                NodeLifecycleAuditEntity.created_at_unix.desc(),
                NodeLifecycleAuditEntity.id.desc(),
            )
            .limit(limit)
            .all()
        )
        return [_entity_to_dict(row) for row in rows]


def latest_event(user_id: int, node: str, action: str) -> Optional[Dict]:
    with get_db() as session:
        row = (
            session.query(NodeLifecycleAuditEntity)
            .filter_by(user_id=user_id, node=node, action=action)
            .order_by(
                NodeLifecycleAuditEntity.created_at_unix.desc(),
                NodeLifecycleAuditEntity.id.desc(),
            )
            .first()
        )
        return _entity_to_dict(row) if row else None
