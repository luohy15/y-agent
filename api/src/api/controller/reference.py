"""Reference picker API for the chat composer (todo 5011).

Plain `def` routes: module-carrier search delegates to the published module's
JSON route through `published_module_json`, which must run off the event loop
(FastAPI executes sync routes in a worker thread with the request owner bound).
Note-path existence/opening falls back from owner note rows to a node stat of
an unregistered file under a filesystem-backed note root or the assets root.
"""

import asyncio
from typing import List

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from storage.service import reference as reference_service
from storage.util.singleflight import coalesce

router = APIRouter(prefix="/reference")


class ReferenceItem(BaseModel):
    entity_type: str = ""
    id: str = ""


class BatchExistsRequest(BaseModel):
    references: List[ReferenceItem]


def _note_path_file_exists(user_id: int, value: str) -> bool:
    """Check a note-root, assets or live-note-directory file on the owner's node."""
    ident = value.strip() if isinstance(value, str) else ""
    if not ident or not (
        reference_service.is_note_root_file_path(ident)
        or reference_service.is_asset_file_path(ident)
        or reference_service.is_under_live_note_directory(user_id, ident)
    ):
        return False
    from api.note_file_meta import note_file_exists

    return asyncio.run(note_file_exists(user_id, ident))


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
    """Resolve a note id or content_key path to its content_key (empty when absent)."""
    user_id = request.state.user_id
    content_key = reference_service.note_content_key(user_id, note_id)
    if not content_key and _note_path_file_exists(user_id, note_id):
        content_key = note_id.strip()
    return {"content_key": content_key or ""}


def _batch_pairs(references: List[ReferenceItem]):
    pairs = []
    seen = set()
    for item in references:
        entity_type = item.entity_type.strip()
        ident = item.id.strip()
        key = f"{entity_type}:{ident}"
        if key in seen:
            continue
        seen.add(key)
        pairs.append((entity_type, ident))
    if len(pairs) > reference_service.MAX_REFERENCE_CANDIDATES:
        raise HTTPException(status_code=422, detail="too many references")
    return pairs


@router.get("/exists")
async def reference_exists(
    request: Request,
    entity_type: str = Query(""),
    id: str = Query(""),
):
    """Owner-scoped existence check for one referenced object."""
    user_id = request.state.user_id
    pairs = _batch_pairs([ReferenceItem(entity_type=entity_type, id=id)])
    key = ("reference_exists", user_id, tuple(pairs))

    async def load():
        return await asyncio.to_thread(reference_service.resolve_references, user_id, pairs)

    resolved = await coalesce(key, load)
    return {"exists": bool(resolved.get(pairs[0][0] + ":" + pairs[0][1], False))}


@router.post("/exists/batch")
def reference_exists_batch(
    request: Request,
    req: BatchExistsRequest,
):
    """Owner-scoped batch existence check for up to 200 unique references."""
    user_id = request.state.user_id
    pairs = _batch_pairs(req.references)
    return {"references": reference_service.resolve_references(user_id, pairs)}
