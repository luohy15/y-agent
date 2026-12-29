from typing import List, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, field_validator, model_validator
from storage.role import legacy_topic_to_role, validate_role

from storage.service import routine as routine_service

router = APIRouter(prefix="/routine")


def _get_user_id(request: Request) -> int:
    return request.state.user_id


class RoutineRoleRequest(BaseModel):
    target_role: Optional[str] = None
    target_topic: Optional[str] = None  # deprecated input alias
    target_skill: Optional[str] = None

    @field_validator("target_role")
    @classmethod
    def check_role(cls, value):
        return validate_role(value)

    @model_validator(mode="after")
    def map_legacy_topic(self):
        if "target_role" not in self.model_fields_set and self.target_topic is not None:
            self.target_role = legacy_topic_to_role(self.target_topic)
            if self.target_role is None and not self.target_skill:
                self.target_skill = self.target_topic or None
        return self


class CreateRoutineRequest(RoutineRoleRequest):
    name: str
    schedule: str
    message: Optional[str] = None
    description: Optional[str] = None
    target_role: Optional[str] = None
    target_skill: Optional[str] = None
    work_dir: Optional[str] = None
    bot_name: Optional[str] = None
    guard: Optional[str] = None
    enabled: bool = True
    action: str = "chat"
    command: Optional[List[str]] = None
    vm_name: Optional[str] = None
    wake_vm: bool = True


class UpdateRoutineRequest(RoutineRoleRequest):
    routine_id: str
    name: Optional[str] = None
    schedule: Optional[str] = None
    message: Optional[str] = None
    description: Optional[str] = None
    target_role: Optional[str] = None
    target_skill: Optional[str] = None
    work_dir: Optional[str] = None
    bot_name: Optional[str] = None
    guard: Optional[str] = None
    action: Optional[str] = None
    command: Optional[List[str]] = None
    vm_name: Optional[str] = None
    wake_vm: Optional[bool] = None


class RoutineIdRequest(BaseModel):
    routine_id: str


@router.get("/list")
def list_routines(
    request: Request,
    enabled: Optional[bool] = Query(None),
    limit: int = Query(50),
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
):
    user_id = _get_user_id(request)
    routines = routine_service.list_routines(
        user_id, enabled=enabled, limit=limit, tag=tag,
        on=on, from_=from_, to=to,
        created_on=created_on, created_from=created_from, created_to=created_to,
        updated_on=updated_on, updated_from=updated_from, updated_to=updated_to,
    )
    return [r.to_dict() for r in routines]


@router.get("/detail")
def get_routine(request: Request, routine_id: str = Query(...)):
    user_id = _get_user_id(request)
    routine = routine_service.get_routine(user_id, routine_id)
    if not routine:
        raise HTTPException(status_code=404, detail="Routine not found")
    return routine.to_dict()


@router.post("")
def create_routine(req: CreateRoutineRequest, request: Request):
    user_id = _get_user_id(request)
    try:
        routine = routine_service.add_routine(
            user_id,
            req.name,
            req.schedule,
            req.message,
            description=req.description,
            target_role=req.target_role,
            target_topic=req.target_topic if legacy_topic_to_role(req.target_topic) is None else None,
            target_skill=req.target_skill,
            work_dir=req.work_dir,
            bot_name=req.bot_name,
            guard=req.guard,
            enabled=req.enabled,
            action=req.action,
            command=req.command,
            vm_name=req.vm_name,
            wake_vm=req.wake_vm,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return routine.to_dict()


@router.post("/update")
def update_routine(req: UpdateRoutineRequest, request: Request):
    user_id = _get_user_id(request)
    fields = {k: v for k, v in req.model_dump(exclude={"routine_id", "target_topic"}).items() if v is not None}
    if "target_role" in req.model_fields_set:
        fields["target_role"] = req.target_role
    if "bot_name" in req.model_fields_set:
        fields["bot_name"] = req.bot_name
    if not fields:
        raise HTTPException(status_code=400, detail="No fields to update")
    try:
        routine = routine_service.update_routine(user_id, req.routine_id, **fields)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if not routine:
        raise HTTPException(status_code=404, detail="Routine not found")
    return routine.to_dict()


@router.post("/enable")
def enable_routine(req: RoutineIdRequest, request: Request):
    user_id = _get_user_id(request)
    routine = routine_service.enable_routine(user_id, req.routine_id)
    if not routine:
        raise HTTPException(status_code=404, detail="Routine not found")
    return routine.to_dict()


@router.post("/disable")
def disable_routine(req: RoutineIdRequest, request: Request):
    user_id = _get_user_id(request)
    routine = routine_service.disable_routine(user_id, req.routine_id)
    if not routine:
        raise HTTPException(status_code=404, detail="Routine not found")
    return routine.to_dict()


@router.post("/delete")
def delete_routine(req: RoutineIdRequest, request: Request):
    user_id = _get_user_id(request)
    ok = routine_service.delete_routine(user_id, req.routine_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Routine not found")
    return {"ok": True}


@router.post("/run")
def run_routine(req: RoutineIdRequest, request: Request):
    user_id = _get_user_id(request)
    try:
        chat_id = routine_service.fire_routine(user_id, req.routine_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"fire_routine failed: {e}") from e
    return {"ok": True, "chat_id": chat_id}
