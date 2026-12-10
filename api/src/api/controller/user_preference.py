from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from storage.dto.user_preference import UserPreference
from storage.repository.user_preference import PreferenceRevisionConflict
from storage.service import user_preference as user_pref_service

router = APIRouter(prefix="/user-preference")


def _get_user_id(request: Request) -> int:
    return request.state.user_id


class UpsertPreferenceRequest(BaseModel):
    key: str
    value: Optional[Any] = None
    base_revision: Optional[int] = None


_MAX_BATCH_KEYS = 50


def _empty_response(key: str) -> dict:
    return {"key": key, "value": None, "updated_at": None}


def _conflict_body(key: str, current: Optional[UserPreference]) -> dict:
    if current is None:
        return {"key": key, "value": None, "updated_at": None, "updated_at_unix": 0}
    return current.to_dict()


@router.get("/batch")
async def get_preferences_batch(request: Request, keys: str = Query("")):
    user_id = _get_user_id(request)
    parsed_keys = list(dict.fromkeys(part.strip() for part in keys.split(",") if part.strip()))
    if len(parsed_keys) > _MAX_BATCH_KEYS:
        raise HTTPException(
            status_code=400,
            detail=f"Too many keys requested (max {_MAX_BATCH_KEYS})",
        )
    if not parsed_keys:
        return {"items": {}}
    found = user_pref_service.get_preferences(user_id, parsed_keys)
    return {
        "items": {
            key: (found[key].to_dict() if key in found else _empty_response(key))
            for key in parsed_keys
        }
    }


@router.get("")
async def get_preference(request: Request, key: str = Query(...)):
    user_id = _get_user_id(request)
    pref = user_pref_service.get_preference(user_id, key)
    if pref is None:
        return _empty_response(key)
    return pref.to_dict()


@router.put("")
async def upsert_preference(req: UpsertPreferenceRequest, request: Request):
    user_id = _get_user_id(request)
    try:
        pref = user_pref_service.upsert_preference(
            user_id, req.key, req.value, base_revision=req.base_revision
        )
    except PreferenceRevisionConflict as exc:
        raise HTTPException(
            status_code=409,
            detail=_conflict_body(req.key, exc.current),
        ) from exc
    return pref.to_dict()


@router.delete("")
async def delete_preference(request: Request, key: str = Query(...)):
    user_id = _get_user_id(request)
    deleted = user_pref_service.delete_preference(user_id, key)
    return {"deleted": deleted}
