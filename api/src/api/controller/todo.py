import asyncio
from typing import List, Optional, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictInt

from storage import todo_list_timing
from storage.service import todo as todo_service
from storage.service import leader_claim as leader_claim_service
from storage.service.leader_claim import LeaderClaimError, LeaderClaimInvalid
from api.runtime_evidence import refresh_runtime_evidence

router = APIRouter(prefix="/todo")


def _get_user_id(request: Request) -> int:
    return request.state.user_id


class CreateTodoRequest(BaseModel):
    sla: Optional[str] = None
    pinned: bool = False
    name: str
    desc: Optional[str] = None
    tags: Optional[List[str]] = None
    due_date: Optional[str] = None
    priority: Optional[str] = None
    language: Optional[str] = None


class UpdateTodoRequest(BaseModel):
    model_config = {"extra": "forbid"}

    todo_id: str
    name: Optional[str] = None
    desc: Optional[str] = None
    tags: Optional[List[str]] = None
    due_date: Optional[str] = None
    priority: Optional[str] = None
    progress: Optional[str] = None
    language: Optional[str] = None
    status: Optional[Literal["pending", "active", "awaiting", "completed", "deleted"]] = None
    awaiting: Optional[str] = None
    awaiting_until: Optional[str] = None


@router.get("/list")
def list_todos(
    request: Request,
    status: Optional[str] = Query(None),
    priority: Optional[str] = Query(None),
    query: Optional[str] = Query(None),
    open: Optional[bool] = Query(None),
    overdue: Optional[bool] = Query(None),
    tag: Optional[str] = Query(None),
    on: Optional[str] = Query(None),
    from_: Optional[str] = Query(None, alias="from"),
    to: Optional[str] = Query(None),
    created_on: Optional[str] = Query(None),
    created_from: Optional[str] = Query(None),
    created_to: Optional[str] = Query(None),
    updated_on: Optional[str] = Query(None),
    updated_from: Optional[str] = Query(None),
    updated_to: Optional[str] = Query(None),
    limit: int = Query(50),
    offset: int = Query(0),
    awaiting: Optional[str] = Query(None),
    include_history: bool = Query(False),
    sort: Optional[Literal["todo_id", "priority", "updated_at", "sla_due_at"]] = Query(None),
    order: Literal["asc", "desc"] = Query("desc"),
):
    timing = todo_list_timing.begin()
    ok = False
    try:
        if awaiting is not None:
            raise HTTPException(
                status_code=400,
                detail="awaiting filter is removed; use status=awaiting",
            )
        user_id = _get_user_id(request)
        todos = todo_service.list_todos(
            user_id,
            status=status,
            priority=priority,
            query=query,
            open=open,
            overdue=overdue,
            tag=tag,
            on=on, from_=from_, to=to,
            created_on=created_on, created_from=created_from, created_to=created_to,
            updated_on=updated_on, updated_from=updated_from, updated_to=updated_to,
            limit=limit,
            offset=offset,
            include_history=include_history,
            sort=sort,
            order=order,
        )
        with todo_list_timing.stage("enrich"):
            todo_service.attach_next_wakeup(user_id, todos)
            todo_service.attach_pending_release_waiter(user_id, todos)
            if any(t.status == "active" for t in todos):
                refresh_runtime_evidence(user_id)
            todo_service.attach_runtime_evidence(user_id, todos)
        with todo_list_timing.stage("to_dict"):
            result = [t.to_dict() for t in todos]

        # Batch-lookup chat status for all todo_ids (trace_id == todo_id)
        todo_ids = [t.todo_id for t in todos]
        if todo_ids:
            chat_status = getattr(todos, "trace_flags", None)
            if chat_status is None:
                from storage.repository.chat import get_trace_chat_status
                with todo_list_timing.stage("flags"):
                    chat_status = get_trace_chat_status(user_id, todo_ids)
            for item in result:
                cs = chat_status.get(item["todo_id"], {})
                item["has_running"] = cs.get("has_running", False)

        if timing is None:
            ok = True
            return result
        # A timed request encodes here, as FastAPI would, so the encode stage
        # is measured inside the handler.
        with todo_list_timing.stage("encode"):
            response = JSONResponse(jsonable_encoder(result))
        ok = True
        return response
    finally:
        todo_list_timing.finish(
            timing,
            status=status,
            limit=limit,
            include_history=include_history,
            count=len(todos) if ok else None,
            ok=ok,
        )


def _detail_payload_sync(user_id: int, todo, *, claim_view: Optional[dict] = None):
    todo_service.attach_next_wakeup(user_id, [todo])
    todo_service.attach_pending_release_waiter(user_id, [todo])
    if todo.status == "active":
        refresh_runtime_evidence(user_id)
    todo_service.attach_runtime_evidence(user_id, [todo])
    todo_service.attach_language(user_id, [todo])
    result = todo.to_dict()
    result["leader_claim"] = claim_view or leader_claim_service.get_view(todo)

    # Include associated notes, with read-time file metadata for non-.md rows
    from storage.service import note_todo_relation as relation_service
    from storage.repository.note import get_notes_by_ids
    note_ids = relation_service.list_visible_note_ids(user_id, todo.todo_id)
    notes = [n.to_dict() for n in get_notes_by_ids(user_id, note_ids)] if note_ids else None

    from storage.service import link_todo_relation as link_relation_service
    result["links"] = link_relation_service.list_links_for_todo(user_id, todo.todo_id)
    return result, notes


def _load_todo_detail_sync(user_id: int, todo_id: str):
    todo = todo_service.get_todo(user_id, todo_id)
    if not todo:
        return None
    return _detail_payload_sync(user_id, todo)


@router.get("/detail")
async def get_todo(request: Request, todo_id: str = Query(...)):
    user_id = _get_user_id(request)
    detail = await asyncio.to_thread(_load_todo_detail_sync, user_id, todo_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Todo not found")
    result, notes = detail
    if notes is not None:
        from api.note_file_meta import attach_note_file_meta
        await attach_note_file_meta(user_id, notes)
        result["notes"] = notes
    return result


@router.post("")
def create_todo(req: CreateTodoRequest, request: Request):
    user_id = _get_user_id(request)
    try:
        todo = todo_service.create_todo(
            user_id, req.name, desc=req.desc, tags=req.tags,
            due_date=req.due_date, priority=req.priority, sla=req.sla, pinned=req.pinned,
            language=req.language,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return todo.to_dict()


@router.post("/update")
async def update_todo(req: UpdateTodoRequest, request: Request):
    user_id = _get_user_id(request)
    fields = req.model_dump(exclude={"todo_id"}, exclude_unset=True)
    if not fields:
        raise HTTPException(status_code=400, detail="No fields to update")
    try:
        todo = await asyncio.to_thread(todo_service.update_todo, user_id, req.todo_id, **fields)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not todo:
        raise HTTPException(status_code=404, detail="Todo not found")
    return todo.to_dict()


class SetHandleRequest(BaseModel):
    todo_id: str
    chat_id: str


@router.post("/handle")
async def set_handle(req: SetHandleRequest, request: Request):
    """Retired (todo 5203): accepted for old callers as a no-op."""
    user_id = _get_user_id(request)
    try:
        todo = await asyncio.to_thread(todo_service.set_handle, user_id, req.todo_id, req.chat_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not todo:
        raise HTTPException(status_code=404, detail="Todo not found")
    return todo.to_dict()


class MachineWaitRequest(BaseModel):
    model_config = {"extra": "forbid"}

    todo_id: str
    on: Optional[str] = None
    chat_id: Optional[str] = None
    until: Optional[StrictInt] = None
    clear: bool = False


@router.post("/wait")
async def machine_wait(req: MachineWaitRequest, request: Request):
    user_id = _get_user_id(request)
    try:
        if req.clear:
            if req.model_fields_set & {"on", "chat_id", "until"}:
                raise ValueError("clear cannot be combined with on, chat_id or until")
            todo = await asyncio.to_thread(todo_service.clear_machine_wait, user_id, req.todo_id)
        else:
            todo = await asyncio.to_thread(
                todo_service.set_machine_wait, user_id, req.todo_id, req.on, req.chat_id, req.until,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not todo:
        raise HTTPException(status_code=404, detail="Todo not found")
    return todo.to_dict()


class PinTodoRequest(BaseModel):
    sla: Optional[str] = None
    todo_id: str
    pinned: bool


@router.post("/pin")
def pin_todo(req: PinTodoRequest, request: Request):
    user_id = _get_user_id(request)
    try:
        todo = todo_service.pin_todo(user_id, req.todo_id, req.pinned, req.sla)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not todo:
        raise HTTPException(status_code=404, detail="Todo not found")
    return todo.to_dict()


def _leader_http(exc: LeaderClaimError) -> HTTPException:
    if isinstance(exc, LeaderClaimInvalid):
        return HTTPException(status_code=422, detail={"error": "invalid", "reason": exc.reason})
    return HTTPException(
        status_code=409,
        detail={"error": "conflict", "reason": exc.reason, "owner": exc.owner},
    )


class ClaimTodoRequest(BaseModel):
    todo_id: str
    chat_id: str
    takeover_from: Optional[str] = None


class ReleaseTodoRequest(BaseModel):
    todo_id: str
    chat_id: str
    handoff: Optional[str] = None


@router.post("/claim")
async def claim_todo(req: ClaimTodoRequest, request: Request):
    user_id = _get_user_id(request)
    try:
        result = await asyncio.to_thread(
            leader_claim_service.claim_todo, user_id, req.todo_id, req.chat_id, req.takeover_from,
        )
    except LeaderClaimError as exc:
        raise _leader_http(exc) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Todo not found")
    view, outcome = result
    return {"status": outcome, "leader_claim": view}


@router.post("/release")
async def release_todo(req: ReleaseTodoRequest, request: Request):
    user_id = _get_user_id(request)
    try:
        result = await asyncio.to_thread(
            leader_claim_service.release_todo, user_id, req.todo_id, req.chat_id, req.handoff,
        )
    except LeaderClaimError as exc:
        raise _leader_http(exc) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Todo not found")
    view, outcome = result
    return {"status": outcome, "leader_claim": view}


class OpenTodoRequest(BaseModel):
    todo_id: str
    chat_id: str


def _open_todo_sync(user_id: int, todo_id: str, chat_id: str):
    result = leader_claim_service.open_todo(user_id, todo_id, chat_id)
    if result is None:
        return None
    todo, outcome = result
    payload, notes = _detail_payload_sync(user_id, todo)
    payload["open"] = outcome
    return payload, notes


@router.post("/open")
async def open_todo(req: OpenTodoRequest, request: Request):
    """Claim and activate a todo in one transaction, returning its full detail."""
    user_id = _get_user_id(request)
    try:
        detail = await asyncio.to_thread(_open_todo_sync, user_id, req.todo_id, req.chat_id)
    except LeaderClaimError as exc:
        raise _leader_http(exc) from exc
    if detail is None:
        raise HTTPException(status_code=404, detail="Todo not found")
    result, notes = detail
    if notes is not None:
        from api.note_file_meta import attach_note_file_meta
        await attach_note_file_meta(user_id, notes)
        result["notes"] = notes
    return result


class UpdateStatusRequest(BaseModel):
    todo_id: str
    status: Literal["pending", "active", "awaiting", "completed", "deleted"]
    chat_id: Optional[str] = None
    notice: Optional[str] = None
    result: Optional[str] = None


@router.post("/status")
async def update_status(req: UpdateStatusRequest, request: Request):
    user_id = _get_user_id(request)
    extra = {"result": req.result} if req.result is not None else {}
    try:
        todo = await asyncio.to_thread(
            todo_service.update_status,
            user_id, req.todo_id, req.status, req.chat_id, req.notice, **extra,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not todo:
        raise HTTPException(status_code=404, detail="Todo not found")
    return todo.to_dict()


class BulkUpdateRequest(BaseModel):
    todo_ids: List[str]
    status: Optional[Literal["pending", "active", "awaiting", "completed", "deleted"]] = None
    priority: Optional[str] = None
    pinned: Optional[bool] = None


@router.post("/bulk_update")
def bulk_update(req: BulkUpdateRequest, request: Request):
    user_id = _get_user_id(request)
    try:
        count = todo_service.bulk_update_todos(
            user_id,
            req.todo_ids,
            status=req.status,
            priority=req.priority,
            pinned=req.pinned,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "count": count}


class RenewTodoRequest(BaseModel):
    todo_id: str
    sla: Optional[str] = None


@router.post("/renew")
def renew_todo(req: RenewTodoRequest, request: Request):
    try:
        todo = todo_service.renew_todo(_get_user_id(request), req.todo_id, req.sla)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not todo:
        raise HTTPException(status_code=404, detail="Todo not found")
    return todo.to_dict()


@router.get("/audit")
def audit_todos(request: Request):
    return todo_service.audit_todos(_get_user_id(request))


@router.post("/audit/notify")
async def notify_sla_digest(request: Request):
    sent = await asyncio.to_thread(todo_service.notify_sla_digest, _get_user_id(request))
    return {"sent": sent}
