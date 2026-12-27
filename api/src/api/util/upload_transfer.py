"""Signed multipart upload reception and control-plane transfer (todo 5103)."""

from __future__ import annotations

import asyncio
import json
import os
import posixpath
import shlex

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from loguru import logger
from starlette.datastructures import UploadFile as StarletteUploadFile

from api.util.file_context import UPLOAD_RESULT_HEADER
from storage.service import upload_placement


async def _abort_upload(row, lease_token: str, result: str = "error") -> None:
    from storage.service import upload_job as uploads

    try:
        await asyncio.to_thread(
            uploads.finish_placement, row["user_id"], row["upload_id"], lease_token, result
        )
    except Exception:
        logger.warning("[upload] abort state update failed upload={}", row["upload_id"])


async def handle_upload_request(request, *, route: str, place_local: bool):
    """Authenticate one signed multipart POST, place the bytes and update the job."""
    from storage.service import upload_job as uploads
    from storage.service import vm_config

    try:
        payload = uploads.verify_upload_token(request.query_params.get("t"), route=route)
        if route == "file":
            local_instance = (
                os.environ.get("Y_AGENT_FILE_SERVICE_INSTANCE_ID") or ""
            ).strip()
            if not local_instance or payload.get("instance") != local_instance:
                raise uploads.UploadError("The upload authorization is invalid.", 403)
            user_id = payload.get("user")
            if type(user_id) is not int or user_id <= 0:
                raise uploads.UploadError("The upload authorization is invalid.", 403)
            instance_id = await asyncio.to_thread(
                vm_config.get_ec2_instance_id, user_id, vm_config.DEFAULT_NODE
            )
            if (instance_id or "").strip() != local_instance:
                raise uploads.UploadError("The upload authorization is invalid.", 403)
        row, lease_token = await asyncio.to_thread(uploads.begin_upload, payload)
    except uploads.UploadError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    if lease_token is None:
        return {"ok": True, "state": "saved"}

    form = None
    try:
        try:
            form = await request.form()
        except Exception:
            await _abort_upload(row, lease_token)
            raise HTTPException(
                status_code=400,
                detail="The uploaded file could not be read.",
            ) from None
        try:
            files = [
                value for value in form.getlist("file")
                if isinstance(value, StarletteUploadFile)
            ]
            if len(files) != 1:
                await _abort_upload(row, lease_token)
                raise HTTPException(
                    status_code=400,
                    detail="The multipart request must include exactly one file field.",
                )
            upload_file = files[0]
            if place_local:
                _row, result = await asyncio.to_thread(
                    uploads.accept_local_stream, row, lease_token, upload_file.file
                )
            else:
                _row, result = await asyncio.to_thread(
                    uploads.accept_remote_stream,
                    row,
                    lease_token,
                    upload_file.file,
                    place_remote_file,
                )
        finally:
            try:
                for value in form.getlist("file"):
                    if isinstance(value, StarletteUploadFile):
                        await value.close()
            except Exception:
                pass
    except HTTPException:
        raise
    except Exception:
        logger.exception("[upload] placement failed upload={}", row["upload_id"])
        await _abort_upload(row, lease_token)
        raise HTTPException(status_code=503, detail=uploads.DID_NOT_FINISH) from None

    if result in {"saved", "already_placed"}:
        return {"ok": True}
    if result in {"destination_changed", "not_a_directory"}:
        # The transport succeeded; the failed row (and its exact error sentence)
        # is discovered by the client's normal status poll, matching the old
        # worker-placement failure UX.
        return {"ok": True, "state": "failed"}
    if result == "checksum_mismatch":
        raise HTTPException(status_code=400, detail=uploads.CHECKSUM_MISMATCH)
    raise HTTPException(status_code=503, detail=uploads.DID_NOT_FINISH)


def _remote_script(client, script: str, payload: dict, *, work_dir: str, timeout: float) -> dict:
    command = "python3 -c " + shlex.quote(script)
    if work_dir:
        command = "cd " + shlex.quote(work_dir) + " && " + command
    try:
        stdin_ch, stdout_ch, stderr_ch = client.exec_command(command, timeout=timeout)
        stdin_ch.write(json.dumps(payload))
        stdin_ch.close()
        output = stdout_ch.read().decode("utf-8", errors="replace")
        stderr_ch.read()
        status = stdout_ch.channel.recv_exit_status()
    except Exception:
        return {"result": "error"}
    if status != 0:
        return {"result": "error"}
    for line in reversed(output.splitlines()):
        candidate = line.strip()
        if not candidate:
            continue
        try:
            data = json.loads(candidate)
        except ValueError:
            return {"result": "error"}
        return data if isinstance(data, dict) else {"result": "error"}
    return {"result": "error"}


def _open_target_client(row):
    from agent.chat_target import close_owned_client, layout, open_owned_client, prepare_jump_launch
    from storage.service import vm_config

    canonical = vm_config.normalize_node_name(row["vm_name"])
    node = layout(row["user_id"], canonical, allow_disabled=True)
    try:
        return open_owned_client(node), close_owned_client
    except Exception:
        if getattr(node, "transport", "vm") == "vm":
            return open_owned_client(node), close_owned_client
        # A jump node may be hibernating; wake it through the anchor and retry once.
        prepare_jump_launch(node)
        return open_owned_client(node), close_owned_client


def place_remote_file(row, lease_token: str, local_path: str) -> str:
    """SFTP the spooled file to the target node and commit it under its flock."""
    job = {
        "upload_id": row["upload_id"],
        "lease_token": lease_token,
        "dest_dir": row["dest_dir"],
        "filename": row["filename"],
        "size_bytes": row["size_bytes"],
        "expected_checksum_sha256_b64": row["expected_checksum_sha256_b64"],
        "overwrite_ack": bool(row["overwrite_ack"]),
        "work_dir": row["work_dir"] or "",
    }
    client = None
    close = None
    try:
        try:
            client, close = _open_target_client(row)
        except Exception:
            logger.warning("[upload] remote node connect failed upload={}", row["upload_id"])
            return "error"
        prepared = _remote_script(
            client,
            upload_placement.REMOTE_PREPARE_SCRIPT,
            job,
            work_dir=job["work_dir"],
            timeout=60,
        )
        result = prepared.get("result")
        if result != "ready":
            return result if isinstance(result, str) and result in {
                "already_placed", "destination_changed", "not_a_directory"
            } else "error"
        directory = prepared.get("directory")
        if not isinstance(directory, str) or not directory or "\0" in directory:
            return "error"
        part = posixpath.join(
            directory, f"{upload_placement.PART_PREFIX}{job['upload_id']}.{lease_token}.part"
        )
        sftp = None
        try:
            sftp = client.open_sftp()
            with open(local_path, "rb") as source, sftp.open(part, "wb") as target:
                while True:
                    block = source.read(262144)
                    if not block:
                        break
                    target.write(block)
            sftp.chmod(part, 0o600)
        except Exception:
            if sftp is not None:
                try:
                    sftp.remove(part)
                except Exception:
                    pass
            logger.warning("[upload] remote transfer failed upload={}", row["upload_id"])
            return "error"
        finally:
            if sftp is not None:
                try:
                    sftp.close()
                except Exception:
                    pass
        committed = _remote_script(
            client,
            upload_placement.REMOTE_PLACEMENT_SCRIPT,
            {**job, "directory": directory},
            work_dir="",
            timeout=300,
        )
        result = committed.get("result")
        if result in {
            "saved", "already_placed", "destination_changed", "not_a_directory",
            "checksum_mismatch",
        }:
            return result
        return "error"
    finally:
        if client is not None and close is not None:
            try:
                close(client)
            except Exception:
                pass

_SIGNED_UPLOAD_RESULTS = frozenset(
    {"saved", "already_placed", "destination_changed", "not_a_directory", "checksum_mismatch"}
)


async def handle_signed_upload_request(request, upload_context: dict):
    """Place one relay-authorized multipart upload without touching the database."""
    upload_id = upload_context.get("upload_id")
    lease_token = upload_context.get("lease_token")
    dest_dir = upload_context.get("dest_dir")
    filename = upload_context.get("filename")
    size_bytes = upload_context.get("size_bytes")
    checksum = upload_context.get("expected_checksum_sha256_b64")
    overwrite_ack = bool(upload_context.get("overwrite_ack"))
    work_dir = upload_context.get("work_dir") or ""
    if (
        not isinstance(upload_id, str)
        or not upload_id
        or not isinstance(lease_token, str)
        or not lease_token
        or not isinstance(dest_dir, str)
        or not dest_dir
        or not isinstance(filename, str)
        or not filename
        or type(size_bytes) is not int
        or not isinstance(checksum, str)
        or not isinstance(work_dir, str)
    ):
        return JSONResponse(
            status_code=403,
            content={"detail": "The upload authorization is invalid."},
            headers={UPLOAD_RESULT_HEADER: "error"},
        )

    def _failed(status_code: int, detail: str):
        return JSONResponse(
            status_code=status_code,
            content={"detail": detail},
            headers={UPLOAD_RESULT_HEADER: "error"},
        )

    form = None
    try:
        try:
            form = await request.form()
        except Exception:
            return _failed(400, "The uploaded file could not be read.")
        try:
            files = [
                value for value in form.getlist("file")
                if isinstance(value, StarletteUploadFile)
            ]
            if len(files) != 1:
                return _failed(
                    400, "The multipart request must include exactly one file field."
                )
            result = await asyncio.to_thread(
                upload_placement.place_local_stream,
                files[0].file,
                upload_id=upload_id,
                lease_token=lease_token,
                dest_dir=dest_dir,
                filename=filename,
                size_bytes=size_bytes,
                expected_checksum_sha256_b64=checksum,
                overwrite_ack=overwrite_ack,
                work_dir=work_dir,
            )
        finally:
            try:
                for value in form.getlist("file"):
                    if isinstance(value, StarletteUploadFile):
                        await value.close()
            except Exception:
                pass
    except Exception:
        logger.exception("[upload] local placement failed upload={}", upload_id)
        return _failed(503, upload_placement.DID_NOT_FINISH)

    headers = {
        UPLOAD_RESULT_HEADER: result if result in _SIGNED_UPLOAD_RESULTS else "error"
    }
    if result in {"saved", "already_placed"}:
        return JSONResponse(content={"ok": True}, headers=headers)
    if result in {"destination_changed", "not_a_directory"}:
        return JSONResponse(content={"ok": True, "state": "failed"}, headers=headers)
    if result == "checksum_mismatch":
        return JSONResponse(
            status_code=400,
            content={"detail": upload_placement.CHECKSUM_MISMATCH},
            headers=headers,
        )
    return JSONResponse(
        status_code=503,
        content={"detail": upload_placement.DID_NOT_FINISH},
        headers=headers,
    )
