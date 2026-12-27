"""Maintainer-only node lifecycle read routes (todo 5124 S6).

Audit events are append-only and quota reconciliation is read-only. Destructive
node operations run through the maintainer-run ``scripts/node_destroy.py`` /
``y node destroy`` path with the maintainer's AWS profile, never from the API
process role.
"""

from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request

from storage.repository import user as user_repo
from storage.service import node_lifecycle_audit as audit_service

router = APIRouter(prefix="/node-lifecycle")


def _require_maintainer(request: Request) -> int:
    from storage.service.user import get_module_maintainer_user_id

    maintainer = get_module_maintainer_user_id()
    if maintainer is None or request.state.user_id != maintainer:
        raise HTTPException(status_code=403, detail="node lifecycle routes require the maintainer")
    return request.state.user_id


@router.get("/audit")
def list_audit(
    request: Request,
    user: Optional[str] = Query(None, description="Target user public id or internal id"),
    node: Optional[str] = Query(None),
    action: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
):
    _require_maintainer(request)
    internal_user_id = None
    if user:
        row = None
        if user.isdigit():
            row = user_repo.get_user_by_id(int(user))
        if row is None:
            row = user_repo.get_user_by_user_id(user)
        if row is None:
            raise HTTPException(status_code=404, detail=f"unknown user: {user}")
        internal_user_id = row.id
    return {
        "events": audit_service.list_events(
            user_id=internal_user_id,
            node=node,
            action=action,
            limit=limit,
        )
    }


@router.get("/quota")
def node_quota(request: Request):
    _require_maintainer(request)
    from agent.node_quota import check_quota

    return check_quota()
