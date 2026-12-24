"""Reference picker API for the chat composer (todo 5011).

Plain `def` routes: module-carrier search delegates to the published module's
JSON route through `published_module_json`, which must run off the event loop
(FastAPI executes sync routes in a worker thread with the request owner bound).
"""

from fastapi import APIRouter, Query, Request

from storage.service import reference as reference_service

router = APIRouter(prefix="/reference")


@router.get("/types")
def list_reference_types(request: Request):
    """Host taggable entity types followed by the owner's enabled module carriers."""
    user_id = request.state.user_id
    return {"types": reference_service.list_types(user_id)}


@router.get("/search")
def search_references(
    request: Request,
    entity_type: str = Query(""),
    q: str = Query(""),
    limit: int = Query(6),
):
    """Search one entity type; `{items: [{id, title}], total}` with at most 6 items."""
    user_id = request.state.user_id
    return reference_service.search(user_id, entity_type, q, limit)


@router.get("/note-path")
def note_reference_path(
    request: Request,
    note_id: str = Query(""),
):
    """Resolve a note reference id to its owner-scoped content_key (empty when absent)."""
    user_id = request.state.user_id
    return {"content_key": reference_service.note_content_key(user_id, note_id) or ""}


@router.get("/exists")
def reference_exists(
    request: Request,
    entity_type: str = Query(""),
    id: str = Query(""),
):
    """Owner-scoped existence check for one referenced object."""
    user_id = request.state.user_id
    return {"exists": reference_service.exists(user_id, entity_type, id)}
