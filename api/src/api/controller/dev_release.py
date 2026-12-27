"""Publication-ownership routes (todo 3493).

One project has at most one active claim. These routes are the only
database-enforced part of the feature: they serialize claim acquisition and
every later transition. They do not fence git, deploy scripts, CI, module
publication or any already-running job, and `/check` is an observation rather
than a lease.
"""

from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request
from loguru import logger
from pydantic import BaseModel

from storage.service import chat as chat_service
from storage.service import dev_release as release_service
from storage.service.dev_release import (
    DevReleaseDenied, DevReleaseError, DevReleaseInvalid,
)

router = APIRouter(prefix="/dev-release")

MAX_FAILURE_REASON_LENGTH = 500


def _get_user_id(request: Request) -> int:
    return request.state.user_id


def _actor(request: Request) -> str:
    return release_service.actor_user_id(_get_user_id(request))


def _http_error(exc: DevReleaseError) -> HTTPException:
    if isinstance(exc, DevReleaseDenied):
        # No evidence or history in a denial: the caller is not the owner.
        return HTTPException(status_code=403, detail={"error": "denied", "reason": exc.reason})
    if isinstance(exc, DevReleaseInvalid):
        return HTTPException(status_code=422, detail={"error": "invalid", "reason": exc.reason})
    current = exc.current.to_dict() if exc.current is not None else None
    return HTTPException(
        status_code=409,
        detail={"error": "conflict", "reason": exc.reason, "current": current},
    )


async def _transition(request: Request, call, *, after=None):
    """Run one ownership transition and project it for the calling account.

    The actor is resolved once and handed to the service, which would otherwise
    look the same account up again for its audit record. `after` runs only once
    the transition has committed -- never while the slot lock is held.
    """
    try:
        actor = _actor(request)
        slot, applied = call(actor)
    except DevReleaseError as exc:
        raise _http_error(exc) from exc
    if after is not None:
        await after(slot)
        slot = release_service.get_slot(slot.project_key)
    return {"status": "applied" if applied else "unchanged",
            "slot": slot.to_dict(actor_user_id=actor)}


class ClaimRequest(BaseModel):
    project: str
    trace_id: str
    chat_id: str
    expected_generation: int
    request_id: str
    target: Optional[str] = None


class ReleaseRequest(BaseModel):
    project: str
    trace_id: str
    chat_id: str
    expected_generation: int
    claim_id: str
    request_id: str
    outcome_reference: str
    quiescence_evidence: str


class HandoffRequest(BaseModel):
    project: str
    trace_id: str
    chat_id: str
    expected_generation: int
    claim_id: str
    request_id: str
    new_owner_chat_id: str


class PublisherRequest(BaseModel):
    project: str
    trace_id: str
    chat_id: str
    expected_generation: int
    claim_id: str
    request_id: str
    publisher_chat_id: Optional[str] = None
    quiescence_evidence: Optional[str] = None


class TakeoverRequest(BaseModel):
    project: str
    new_owner_trace_id: str
    new_owner_chat_id: str
    expected_generation: int
    claim_id: str
    request_id: str
    authorization_reference: str
    quiescence_evidence: str


class EnqueueRequest(BaseModel):
    project: str
    trace_id: str
    chat_id: str
    waiter_id: str
    request_id: str
    authorization_reference: str
    baseline_sha: str
    candidate_sha: str
    todo_ids: list
    target: Optional[str] = None
    delegate_chat_id: Optional[str] = None
    delegate_message: Optional[str] = None


class DispatchRequest(BaseModel):
    project: str
    trace_id: str
    chat_id: str
    expected_generation: int
    claim_id: str
    request_id: str
    message: str
    work_dir: Optional[str] = None
    skill: Optional[str] = None
    bot_name: Optional[str] = None
    bot_tier: Optional[str] = None
    from_role: Optional[str] = None
    quiescence_evidence: Optional[str] = None


class CancelWaiterRequest(BaseModel):
    project: str
    trace_id: str
    chat_id: str
    waiter_id: str
    request_id: str


class CheckRequest(BaseModel):
    project: str
    trace_id: str
    chat_id: str
    expected_generation: int
    claim_id: str
    role: str


@router.get("/detail")
def get_detail(request: Request, project: str = Query(...)):
    try:
        actor = _actor(request)
        slot = release_service.get_slot(project)
        return slot.to_dict(actor_user_id=actor)
    except DevReleaseError as exc:
        raise _http_error(exc) from exc


@router.get("/list")
def list_active(request: Request, limit: int = Query(50)):
    _get_user_id(request)
    slots = release_service.list_active(limit)
    # Ownership projection only: conflict discovery does not expose other
    # accounts' operation evidence.
    return [slot.to_dict() for slot in slots]


@router.post("/claim")
async def claim(req: ClaimRequest, request: Request):
    user_id = _get_user_id(request)
    return await _transition(request, lambda actor: release_service.claim(
        user_id, project=req.project, trace_id=req.trace_id, chat_id=req.chat_id,
        expected_generation=req.expected_generation, request_id=req.request_id,
        target=req.target, actor=actor,
    ))


@router.post("/release")
async def release(req: ReleaseRequest, request: Request):
    user_id = _get_user_id(request)
    # A release that hands the slot to the waiting head also owes that waiter a
    # wakeup; it is attempted after the commit, and the durable receipt makes a
    # failure here recoverable rather than lost.
    return await _transition(request, lambda actor: release_service.release(
        user_id, project=req.project, trace_id=req.trace_id, chat_id=req.chat_id,
        expected_generation=req.expected_generation, claim_id=req.claim_id,
        request_id=req.request_id, outcome_reference=req.outcome_reference,
        quiescence_evidence=req.quiescence_evidence, actor=actor,
    ), after=release_service.deliver_granted_waiter)


@router.post("/handoff")
async def handoff(req: HandoffRequest, request: Request):
    user_id = _get_user_id(request)
    return await _transition(request, lambda actor: release_service.handoff(
        user_id, project=req.project, trace_id=req.trace_id, chat_id=req.chat_id,
        expected_generation=req.expected_generation, claim_id=req.claim_id,
        request_id=req.request_id, new_owner_chat_id=req.new_owner_chat_id, actor=actor,
    ))


@router.post("/publisher")
async def publisher(req: PublisherRequest, request: Request):
    user_id = _get_user_id(request)
    return await _transition(request, lambda actor: release_service.set_publisher(
        user_id, project=req.project, trace_id=req.trace_id, chat_id=req.chat_id,
        expected_generation=req.expected_generation, claim_id=req.claim_id,
        request_id=req.request_id, publisher_chat_id=req.publisher_chat_id,
        quiescence_evidence=req.quiescence_evidence, actor=actor,
    ))


@router.post("/dispatch")
async def dispatch(req: DispatchRequest, request: Request):
    """Bind a fresh deploy chat as publisher, then deliver its execution turn.

    An empty idle chat is created first and bound in the locked publisher
    transition; the message is accepted and the worker enqueued only after that
    binding commits. A failed binding deletes the empty chat and delivers
    nothing. An exact retry reuses the bound chat and re-accepts idempotently.
    """
    user_id = _get_user_id(request)
    try:
        actor = _actor(request)
        fields, slot, replay_chat_id = release_service.prepare_dispatch(
            user_id, project=req.project, trace_id=req.trace_id, chat_id=req.chat_id,
            expected_generation=req.expected_generation, claim_id=req.claim_id,
            request_id=req.request_id, message=req.message, work_dir=req.work_dir,
            skill=req.skill, bot_name=req.bot_name, bot_tier=req.bot_tier,
            from_role=req.from_role, quiescence_evidence=req.quiescence_evidence,
            actor=actor,
        )
    except DevReleaseError as exc:
        raise _http_error(exc) from exc

    async def deliver(chat):
        try:
            await chat_service.deliver_bound_dispatch(
                user_id, chat, fields["message"], trace_id=fields["trace_id"],
                from_chat_id=fields["chat_id"], from_role=fields["from_role"],
                event_id=fields["request_id"], bot_name=fields["bot_name"],
                bot_tier=fields["bot_tier"], work_dir=fields["work_dir"],
                skill=fields["skill"],
            )
        except chat_service.resume_gate.ChatReadOnly as exc:
            logger.warning("[dev-release] dispatch delivery refused chat={} reason={}",
                           chat.id, exc.reason)
            raise HTTPException(status_code=503, detail={
                "error": "delivery_failed",
                "reason": f"chat_read_only:{exc.reason}",
                "binding_committed": True,
                "chat_id": chat.id,
            }) from exc
        except Exception as exc:  # noqa: BLE001 - binding already committed; retry same request
            logger.exception("[dev-release] dispatch delivery failed chat={}", chat.id)
            raise HTTPException(status_code=503, detail={
                "error": "delivery_failed",
                "reason": (str(exc) or type(exc).__name__)[:MAX_FAILURE_REASON_LENGTH],
                "binding_committed": True,
                "chat_id": chat.id,
            }) from exc

    if replay_chat_id is not None:
        existing = await chat_service.get_chat(user_id, replay_chat_id)
        if existing is None:
            raise HTTPException(status_code=503, detail={
                "error": "delivery_failed",
                "reason": f"bound publisher chat {replay_chat_id!r} no longer exists",
                "binding_committed": True,
                "chat_id": replay_chat_id,
            })
        await deliver(existing)
        return {"status": "unchanged", "slot": slot.to_dict(actor_user_id=actor),
                "chat_id": existing.id}

    from api.controller.chat import _admit_bot_pin, _new_chat_backend
    _admit_bot_pin(user_id, fields["bot_name"], fields["bot_tier"])
    pinned_backend = _new_chat_backend(
        user_id, bot_name=fields["bot_name"], bot_tier=fields["bot_tier"],
        requested=None, execution_target=None,
    )

    chat = await chat_service.create_unstarted_chat(
        user_id, skill=fields["skill"], trace_id=fields["trace_id"],
        work_dir=fields["work_dir"], backend=pinned_backend,
    )
    try:
        slot, applied = release_service.set_publisher(
            user_id, project=fields["project"], trace_id=fields["trace_id"],
            chat_id=fields["chat_id"], expected_generation=fields["expected_generation"],
            claim_id=fields["claim_id"], request_id=fields["request_id"],
            publisher_chat_id=chat.id,
            quiescence_evidence=fields["quiescence_evidence"],
            dispatch_params=fields["dispatch"], actor=actor,
        )
    except DevReleaseError as exc:
        try:
            await chat_service.delete_chat(user_id, chat.id)
        except Exception:
            logger.exception("[dev-release] could not discard unbound dispatch chat={}", chat.id)
        raise _http_error(exc) from exc
    if not applied and slot.publisher_chat_id != chat.id:
        await chat_service.delete_chat(user_id, chat.id)
        raise HTTPException(status_code=409, detail={
            "error": "conflict",
            "reason": "dispatch request did not bind the new chat as publisher",
            "current": slot.to_dict(actor_user_id=actor),
        })
    await deliver(chat)
    return {"status": "applied" if applied else "unchanged",
            "slot": slot.to_dict(actor_user_id=actor), "chat_id": chat.id}


@router.post("/takeover")
async def takeover(req: TakeoverRequest, request: Request):
    user_id = _get_user_id(request)
    return await _transition(request, lambda actor: release_service.takeover(
        user_id, project=req.project, new_owner_trace_id=req.new_owner_trace_id,
        new_owner_chat_id=req.new_owner_chat_id,
        expected_generation=req.expected_generation, claim_id=req.claim_id,
        request_id=req.request_id, authorization_reference=req.authorization_reference,
        quiescence_evidence=req.quiescence_evidence, actor=actor,
    ))


@router.post("/check")
def check(req: CheckRequest, request: Request):
    user_id = _get_user_id(request)
    try:
        actor = _actor(request)
        result = release_service.check(
            user_id, project=req.project, trace_id=req.trace_id, chat_id=req.chat_id,
            claim_id=req.claim_id, expected_generation=req.expected_generation,
            role=req.role, actor=actor,
        )
        return {
            "eligible": result["eligible"],
            "reason": result["reason"],
            "role": result["role"],
            "slot": result["slot"].to_dict(actor_user_id=actor),
        }
    except DevReleaseError as exc:
        raise _http_error(exc) from exc


@router.post("/enqueue")
async def enqueue(req: EnqueueRequest, request: Request):
    """Atomic acquire-or-enqueue for an already-authorized coordinator.

    `granted` means this call owns the slot now; `queued` means the caller
    should end its turn and wait to be woken. Contention is never a question
    for the user and never a takeover.
    """
    user_id = _get_user_id(request)
    try:
        actor = _actor(request)
        slot, waiter, outcome = release_service.enqueue(
            user_id, project=req.project, trace_id=req.trace_id, chat_id=req.chat_id,
            waiter_id=req.waiter_id, request_id=req.request_id,
            authorization_reference=req.authorization_reference,
            baseline_sha=req.baseline_sha, candidate_sha=req.candidate_sha,
            todo_ids=req.todo_ids, target=req.target,
            delegate_chat_id=req.delegate_chat_id,
            delegate_message=req.delegate_message, actor=actor,
        )
    except DevReleaseError as exc:
        raise _http_error(exc) from exc
    # Granting here is an ownership transition like any other, so the waiter it
    # granted is owed the same durable wakeup. The owner chat that just took the
    # slot for itself already acts on the response: no self-wakeup is appended
    # unless the grant bound a delegate publisher (todo 5117).
    if outcome == "granted" and release_service.self_acquired_grant(slot, req.chat_id):
        waiter = release_service.mark_self_acquired(
            slot.project_key, waiter.waiter_id) or waiter
    else:
        await release_service.deliver_granted_waiter(slot)
    slot = release_service.get_slot(slot.project_key)
    return {"status": outcome, "slot": slot.to_dict(actor_user_id=actor),
            "waiter": waiter.to_dict()}


@router.post("/cancel-waiter")
def cancel_waiter(req: CancelWaiterRequest, request: Request):
    """Withdraw a pending registration. An already-granted claim is never released."""
    user_id = _get_user_id(request)
    try:
        actor = _actor(request)
        slot, waiter, outcome = release_service.cancel_waiter(
            user_id, project=req.project, trace_id=req.trace_id, chat_id=req.chat_id,
            waiter_id=req.waiter_id, request_id=req.request_id,
        )
    except DevReleaseError as exc:
        raise _http_error(exc) from exc
    return {"status": outcome, "slot": slot.to_dict(actor_user_id=actor),
            "waiter": waiter.to_dict()}


@router.get("/waiters")
def list_waiters(request: Request, project: Optional[str] = Query(None),
                       limit: int = Query(50)):
    """This account's own waiter receipts, including the frozen candidate."""
    user_id = _get_user_id(request)
    try:
        waiters = release_service.list_waiters(user_id, project=project, limit=limit)
    except DevReleaseError as exc:
        raise _http_error(exc) from exc
    return [waiter.to_dict() for waiter in waiters]
