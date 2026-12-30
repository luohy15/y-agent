from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from storage.service import channel as channel_service, gateway
from storage.service import gateway_delivery as gateway_delivery_service

router = APIRouter(prefix="/gateway")


class SendBody(BaseModel):
    model_config = {"extra": "forbid"}
    text: str = Field(min_length=1, max_length=120000)
    reply_chat: Optional[str] = Field(default=None, pattern=r"^[0-9a-f]{6}$")
    message_type: Optional[str] = Field(default=None, min_length=1, max_length=64)
    todo_id: Optional[str] = Field(default=None, pattern=r"^[0-9]+$")
    chat_id: Optional[str] = Field(default=None, pattern=r"^[0-9a-f]{6}$")


class ConfigBody(BaseModel):
    model_config = {"extra": "forbid"}
    channel: Optional[Literal["wechat", "telegram", "default"]] = None
    fallback: Optional[Literal["on", "off", "default"]] = None


def _user_id(request: Request) -> int:
    return request.state.user_id


@router.get("/channels")
async def channels(request: Request):
    return await run_in_threadpool(channel_service.list_channels, _user_id(request))


@router.post("/channels/{channel}/unbind")
async def unbind_channel(channel: Literal["telegram", "wechat"], request: Request):
    try:
        return await run_in_threadpool(channel_service.unbind, _user_id(request), channel)
    except channel_service.ChannelError as exc:
        raise HTTPException(exc.status, exc.detail) from None


@router.post("/send")
async def send(body: SendBody, request: Request):
    text = body.text.strip()
    if not text:
        raise HTTPException(422, "text is required")
    try:
        result = await run_in_threadpool(
            gateway.send,
            _user_id(request),
            text,
            body.reply_chat,
            message_type=body.message_type or "manual",
            todo_id=body.todo_id,
            chat_id=body.chat_id,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    if result.error == "chat_not_found":
        raise HTTPException(404, "chat not found")
    if not result:
        raise HTTPException(503, result.to_dict())
    return result.to_dict()


@router.get("/status")
async def status(request: Request):
    return await run_in_threadpool(gateway.status, _user_id(request))


@router.put("/config")
async def config(body: ConfigBody, request: Request):
    if body.channel is None and body.fallback is None:
        raise HTTPException(422, "Provide channel or fallback")
    user_id = _user_id(request)

    def _apply():
        if body.channel is not None:
            gateway.set_channel(user_id, body.channel)
        if body.fallback is not None:
            gateway.set_fallback(user_id, body.fallback)
        state = gateway.status(user_id)
        payload = {
            "preference": state["preference"],
            "stored": state["stored"],
            "fallback": state["fallback"],
            "order": state["order"],
        }
        if body.channel is not None:
            payload["channel"] = body.channel
        return payload

    try:
        return await run_in_threadpool(_apply)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@router.get("/stats")
async def stats(
    request: Request,
    days: int = Query(default=7, ge=1, le=365),
    on: Optional[str] = Query(default=None),
    from_: Optional[str] = Query(default=None, alias="from"),
    to: Optional[str] = Query(default=None),
    tz: Optional[str] = Query(default=None),
):
    try:
        return await run_in_threadpool(
            gateway_delivery_service.get_stats,
            _user_id(request),
            days=days,
            on=on,
            from_=from_,
            to=to,
            tz=tz,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@router.get("/deliveries")
async def deliveries(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    days: Optional[int] = Query(default=None, ge=1, le=365),
    channel: Optional[Literal["wechat", "telegram", "none"]] = Query(default=None),
    status: Optional[Literal["queued", "deferred", "sent", "failed", "expired"]] = Query(default=None),
    message_type: Optional[str] = Query(default=None, max_length=64),
    on: Optional[str] = Query(default=None),
    from_: Optional[str] = Query(default=None, alias="from"),
    to: Optional[str] = Query(default=None),
    tz: Optional[str] = Query(default=None),
):
    try:
        return await run_in_threadpool(
            gateway_delivery_service.list_deliveries,
            _user_id(request),
            limit=limit,
            offset=offset,
            days=days,
            channel=channel,
            status=status,
            message_type=message_type,
            on=on,
            from_=from_,
            to=to,
            tz=tz,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
