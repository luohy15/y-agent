from typing import List, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from storage.service import english_word as vocab_service

router = APIRouter(prefix="/english/vocab")


def _get_user_id(request: Request) -> int:
    return request.state.user_id


class MarkRequest(BaseModel):
    status: str
    word_ids: Optional[List[str]] = None
    words: Optional[List[str]] = None


class IgnoreRequest(BaseModel):
    word_ids: Optional[List[str]] = None
    words: Optional[List[str]] = None


class ImportRequest(BaseModel):
    apply: bool = False


class GradeRequest(BaseModel):
    word_id: str
    grade: str


@router.get("/list")
async def list_words(
    request: Request,
    status: Optional[str] = Query(None),
    limit: int = Query(50),
    offset: int = Query(0),
    on: Optional[str] = Query(None),
    from_: Optional[str] = Query(None, alias="from"),
    to: Optional[str] = Query(None),
    created_on: Optional[str] = Query(None),
    created_from: Optional[str] = Query(None),
    created_to: Optional[str] = Query(None),
    updated_on: Optional[str] = Query(None),
    updated_from: Optional[str] = Query(None),
    updated_to: Optional[str] = Query(None),
):
    user_id = _get_user_id(request)
    try:
        rows = vocab_service.list_words(
            user_id,
            status=status,
            limit=limit,
            offset=offset,
            on=on,
            from_=from_,
            to=to,
            created_on=created_on,
            created_from=created_from,
            created_to=created_to,
            updated_on=updated_on,
            updated_from=updated_from,
            updated_to=updated_to,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return [r.to_dict() for r in rows]


@router.post("/mark")
async def mark_words(req: MarkRequest, request: Request):
    user_id = _get_user_id(request)
    try:
        rows = vocab_service.mark_words(
            user_id,
            status=req.status,
            word_ids=req.word_ids,
            words=req.words,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return [r.to_dict() for r in rows]


@router.get("/review")
async def review_words(request: Request, limit: int = Query(50)):
    user_id = _get_user_id(request)
    rows = vocab_service.list_due_words(user_id, limit=limit)
    return [r.to_dict() for r in rows]


@router.post("/review/grade")
async def grade_word(req: GradeRequest, request: Request):
    user_id = _get_user_id(request)
    try:
        row = vocab_service.grade_word(user_id, req.word_id, req.grade)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if row is None:
        raise HTTPException(status_code=404, detail="unknown word")
    return row.to_dict()


@router.post("/ignore")
async def ignore_words(req: IgnoreRequest, request: Request):
    user_id = _get_user_id(request)
    try:
        rows = vocab_service.ignore_words(
            user_id,
            word_ids=req.word_ids,
            words=req.words,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return [r.to_dict() for r in rows]


@router.get("/import/preview")
async def preview_inline_import(request: Request):
    user_id = _get_user_id(request)
    return await vocab_service.preview_inline_history(user_id)


@router.post("/import")
async def import_inline_history(req: ImportRequest, request: Request):
    user_id = _get_user_id(request)
    if req.apply:
        return await vocab_service.apply_inline_history(user_id)
    return await vocab_service.preview_inline_history(user_id)


@router.get("/stats")
async def vocab_stats(request: Request):
    user_id = _get_user_id(request)
    return vocab_service.stats(user_id)
