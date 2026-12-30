import asyncio
import os
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from agent.vm_command import run_vm_command
from api.controller.link import _read_link_content
from api.share_snapshot import delete_snapshot, put_snapshot, read_snapshot
from storage.repository import link as link_repo
from storage.repository import note as note_repo
from storage.repository.chat import get_chat, get_chat_metas
from storage.service import todo_share as share_service
from storage.service.todo_share import TodoShareError, note_title

router = APIRouter(prefix="/todo", tags=["todo-share"])

NOTE_LIMIT = 1_000_000


def _get_user_id(request: Request) -> int:
    return request.state.user_id


class ShareTodoRequest(BaseModel):
    todo_id: str
    to: str
    notes: Optional[List[str]] = None
    chats: Optional[List[str]] = None
    links: Optional[List[str]] = None
    clear_items: bool = False


class VisitTodoRequest(BaseModel):
    share_id: str


def _raise(exc: TodoShareError) -> None:
    raise HTTPException(status_code=exc.status, detail=exc.detail) from exc


def _run(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except TodoShareError as exc:
        _raise(exc)


def _agent_home() -> Path:
    return Path(os.environ.get("Y_AGENT_HOME", str(Path.home()))).resolve()


def _validate_content_key(content_key: str) -> None:
    home = _agent_home()
    path = (home / content_key).resolve()
    if home != path and home not in path.parents:
        raise HTTPException(status_code=422, detail="Note content not found")


async def _read_note_bytes(user_id: int, content_key: str) -> bytes:
    _validate_content_key(content_key)
    # A directory has no body to seal: ``cat`` on one does not fail (its exit
    # code is discarded), so the guard has to stat first. Only a positively
    # detected directory is rejected; an unreachable node keeps prior behavior.
    from api.note_file_meta import ensure_not_directory

    await ensure_not_directory(user_id, content_key)
    try:
        text = await run_vm_command(user_id, ["cat", content_key], timeout=30)
    except Exception as exc:
        raise HTTPException(status_code=422, detail="Note content not found") from exc
    body = text.encode("utf-8")
    if len(body) > NOTE_LIMIT:
        raise HTTPException(status_code=422, detail="Note content exceeds 1 MB")
    return body


def _text(content) -> str:
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict):
                parts.append(str(part.get("text") or ""))
            else:
                parts.append(str(part))
        return "".join(parts)
    if content is None:
        return ""
    return str(content)


def _project_messages(messages) -> List[dict]:
    projected = []
    for message in messages or []:
        data = message.to_dict() if hasattr(message, "to_dict") else dict(message)
        role = data.get("role") or ""
        timestamp = data.get("timestamp")
        extra = {"timestamp": timestamp} if timestamp else {}
        if role == "tool":
            projected.append({"role": role, "content": "", **extra})
            continue
        text = _text(data.get("content"))
        if role == "assistant" and not text.strip():
            continue
        projected.append({"role": role, "content": text, **extra})
    return projected


def _notes_by_id(owner_id: int, note_ids: List[str]) -> dict:
    if not note_ids:
        return {}
    return {note.note_id: note for note in note_repo.get_notes_by_ids(owner_id, note_ids)}


async def _note_payload(item: dict, notes_by_id: dict) -> dict:
    note = notes_by_id.get(item["ref_id"])
    return {
        "note_id": item["ref_id"],
        "title": note_title(note) if note else item["ref_id"],
        "content": await asyncio.to_thread(read_snapshot, item.get("snapshot_key")),
    }


async def _chat_payload(owner_id: int, todo_id: str, chat_id: str, titles: dict) -> Optional[dict]:
    chat = await get_chat(owner_id, chat_id)
    if chat is None or (chat.trace_id or "") != todo_id:
        return None
    return {
        "chat_id": chat_id,
        "title": titles.get(chat_id) or "",
        "messages": _project_messages(chat.messages),
    }


async def _link_payloads(owner_id: int, link_ids: List[str]) -> List[dict]:
    rows = await asyncio.to_thread(link_repo.get_links_by_activity_ids, owner_id, link_ids)
    activities = {row.activity_id: row for row in rows}
    links = []
    for activity_id in link_ids:
        activity = activities.get(activity_id)
        if activity is None:
            continue
        content, _content_status = await _read_link_content(owner_id, activity.content_key)
        summary, _summary_status = await _read_link_content(owner_id, activity.summary_content_key)
        links.append({
            "activity_id": activity.activity_id,
            "link_id": activity.link_id,
            "title": activity.title or "",
            "url": activity.url or "",
            "summary": summary,
            "content": content,
        })
    return links


def _selected_item(items: List[dict], kind: str, ref_id: str) -> Optional[dict]:
    if kind not in {"note", "chat"} or not ref_id:
        return None
    for item in items:
        if item["kind"] == kind and item["ref_id"] == ref_id:
            return item
    return None


def _as_shared_item(kind: str, payload: dict) -> dict:
    if kind == "note":
        return {
            "kind": "note",
            "ref_id": payload["note_id"],
            "title": payload["title"],
            "content": payload["content"],
        }
    return {
        "kind": "chat",
        "ref_id": payload["chat_id"],
        "title": payload["title"],
        "messages": payload["messages"],
    }


async def _shared_detail_payload(meta: dict) -> dict:
    owner_id = meta["owner_id"]
    items = meta["items"]
    note_items = [item for item in items if item["kind"] == "note"]
    notes_by_id = await asyncio.to_thread(
        _notes_by_id, owner_id, [item["ref_id"] for item in note_items],
    )
    notes = [await _note_payload(item, notes_by_id) for item in note_items]
    chat_ids = [item["ref_id"] for item in items if item["kind"] == "chat"]
    titles = await asyncio.to_thread(get_chat_metas, owner_id, chat_ids)
    chats = []
    for chat_id in chat_ids:
        chat = await _chat_payload(owner_id, meta["todo_id"], chat_id, titles)
        if chat is not None:
            chats.append(chat)
    link_ids = [item["ref_id"] for item in items if item["kind"] == "link"]
    return {
        "todo": meta["todo"],
        "notes": notes,
        "chats": chats,
        "links": await _link_payloads(owner_id, link_ids),
    }


async def _shared_item_payload(meta: dict, kind: str, ref_id: str) -> Optional[dict]:
    item = _selected_item(meta["items"], kind, ref_id)
    if item is None:
        return None
    if kind == "note":
        notes_by_id = await asyncio.to_thread(_notes_by_id, meta["owner_id"], [item["ref_id"]])
        payload = await _note_payload(item, notes_by_id)
        return _as_shared_item("note", payload)
    titles = await asyncio.to_thread(get_chat_metas, meta["owner_id"], [item["ref_id"]])
    payload = await _chat_payload(meta["owner_id"], meta["todo_id"], item["ref_id"], titles)
    if payload is None:
        return None
    return _as_shared_item("chat", payload)


@router.post("/share")
async def create_share(req: ShareTodoRequest, request: Request):
    user_id = _get_user_id(request)
    prepared = await asyncio.to_thread(
        _run,
        share_service.prepare_share,
        user_id,
        req.todo_id,
        req.to,
        req.notes,
        req.chats,
        req.links,
        req.clear_items,
    )
    if "all" in (req.notes or []):
        # ``--note all`` means every related note, so one directory must not
        # fail the whole share: drop it from the expansion instead. A note
        # named explicitly still hits the 422 in ``_read_note_bytes``.
        from api.note_file_meta import drop_directory_notes

        prepared["items"] = await drop_directory_notes(user_id, prepared["items"])
    bodies = {}
    for item in prepared["items"]:
        if item["kind"] == "note":
            bodies[item["ref_id"]] = await _read_note_bytes(user_id, item["content_key"])
    keyed = await asyncio.to_thread(
        _run, share_service.snapshot_items, user_id, prepared["share_id"], prepared["items"],
    )
    for item in keyed:
        if item["kind"] == "note":
            await asyncio.to_thread(put_snapshot, item["snapshot_key"], bodies[item["ref_id"]])
    saved = await asyncio.to_thread(
        _run,
        share_service.save_share,
        user_id,
        prepared["recipient_id"],
        prepared["todo_id"],
        prepared["share_id"],
        keyed,
    )
    for key in saved["obsolete_keys"]:
        await asyncio.to_thread(delete_snapshot, key)
    notified = await asyncio.to_thread(
        share_service.notify_share,
        prepared["recipient_id"], prepared["owner_label"], prepared["todo_name"],
        prepared["todo_id"],
    )
    return {
        "share_id": saved["share_id"],
        "notified": notified,
        "items": [{"kind": item["kind"], "ref_id": item["ref_id"]} for item in saved["items"]],
    }


@router.delete("/share")
def delete_share(request: Request, todo_id: str = Query(...), to: str = Query(...)):
    user_id = _get_user_id(request)
    revoked = _run(share_service.revoke_share, user_id, todo_id, to)
    for key in revoked["snapshot_keys"]:
        delete_snapshot(key)
    return {"ok": True}


@router.get("/shares")
def list_shares(request: Request):
    return _run(share_service.list_outgoing, _get_user_id(request))


@router.get("/shared")
def list_shared(request: Request):
    return _run(share_service.list_shared, _get_user_id(request))


@router.get("/shared/detail")
async def shared_detail(request: Request, share_id: str = Query(...)):
    user_id = _get_user_id(request)
    meta = await asyncio.to_thread(_run, share_service.shared_detail, user_id, share_id)
    if meta is None:
        raise HTTPException(status_code=404, detail="Share not found")
    return await _shared_detail_payload(meta)


@router.get("/shared/item")
async def shared_item(
    request: Request,
    kind: str = Query(...),
    ref_id: str = Query(...),
    share_id: Optional[str] = Query(None),
):
    user_id = _get_user_id(request)
    if share_id:
        meta = await asyncio.to_thread(_run, share_service.shared_detail, user_id, share_id)
    else:
        meta = await asyncio.to_thread(share_service.shared_item_by_ref, user_id, kind, ref_id)
    if meta is None:
        raise HTTPException(status_code=404, detail="Share not found")
    payload = await _shared_item_payload(meta, kind, ref_id)
    if payload is None:
        raise HTTPException(status_code=404, detail="Share not found")
    return payload


@router.get("/share/summary")
def share_summary(request: Request):
    return _run(share_service.summary, _get_user_id(request))


@router.post("/visit")
def visit_share(req: VisitTodoRequest, request: Request):
    return _run(share_service.record_visit, _get_user_id(request), req.share_id)


@router.get("/public")
def list_public(request: Request):
    return _run(share_service.list_public, _get_user_id(request))
