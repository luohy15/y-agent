"""Control-plane file relay for ``/api/module/file/*`` (todo 5115, 5124).

CloudFront sends the single file behavior to ``ControlPlaneOrigin`` (nginx on
port 8080); nginx forwards ``^~ /api/module/file/`` here. The relay verifies
the caller credential (JWT, signed photo token/request, or signed upload
token), checks admission, resolves that user's default EC2 node, performs the
database-backed note guard/cleanup and upload-job transitions, and signs a
short-lived internal request context for the node. The node then only does
local filesystem work plus context/signature and local-instance validation, so
a tenant node needs no database credentials. The relay never buffers file
bodies except small JSON guard/upload responses and never logs tokens, query
strings, or Authorization headers.
"""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from typing import Optional

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from loguru import logger

from api.file_relay.auth import (
    DELETE_PATH,
    PHOTO_SIGNED_PATHS,
    RENAME_PATH,
    RelayAuthError,
    authenticate,
)
from api.file_relay.nodes import (
    FILE_SERVICE_PORT,
    NodeLookupError,
    NodeResolver,
    NodeUnavailable,
    ResolvedNode,
    lookup_default_ec2,
)
from api.util.file_context import (
    FILE_CONTEXT_HEADER,
    FILE_SERVICE_HEADER_PREFIX,
    FileContextError,
    UPLOAD_RESULT_HEADER,
    sign_file_context,
)
from api.util.file_note_ops import (
    cleanup_notes_after_delete,
    content_key_from_body,
    list_notes_at_path,
    rename_blocked_detail,
)

ALLOWED_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)
JSON_BODY_PATHS = PHOTO_SIGNED_PATHS | {RENAME_PATH, DELETE_PATH}
MAX_JSON_BODY_BYTES = 1024 * 1024
VALID_UPLOAD_RESULTS = frozenset(
    {"saved", "already_placed", "destination_changed", "not_a_directory", "checksum_mismatch"}
)
CONNECT_TIMEOUT_SECONDS = float(os.environ.get("Y_AGENT_FILE_RELAY_CONNECT_TIMEOUT_SECONDS", "2"))
READ_TIMEOUT_SECONDS = float(os.environ.get("Y_AGENT_FILE_RELAY_READ_TIMEOUT_SECONDS", "120"))


def _upload_job_service():
    from storage.service import upload_job as uploads

    return uploads


@asynccontextmanager
async def _lifespan(app: FastAPI):
    app.state.resolver = NodeResolver()
    app.state.http = httpx.AsyncClient(
        timeout=httpx.Timeout(
            connect=CONNECT_TIMEOUT_SECONDS,
            read=READ_TIMEOUT_SECONDS,
            write=READ_TIMEOUT_SECONDS,
            pool=10.0,
        ),
        limits=httpx.Limits(
            max_connections=200,
            max_keepalive_connections=50,
            keepalive_expiry=30.0,
        ),
        follow_redirects=False,
        trust_env=False,
    )
    try:
        yield
    finally:
        await app.state.http.aclose()


app = FastAPI(title="y-agent file relay", lifespan=_lifespan)


@app.get("/health")
async def health():
    return {"status": "ok"}


def _connection_tokens(values) -> set[str]:
    tokens: set[str] = set()
    for value in values:
        for token in value.split(","):
            name = token.strip().lower()
            if name:
                tokens.add(name)
    return tokens


def _copy_request_headers(request: Request) -> list[tuple[str, str]]:
    tokens = _connection_tokens(request.headers.getlist("connection"))
    headers: list[tuple[str, str]] = []
    for raw_name, raw_value in request.headers.raw:
        name = raw_name.decode("latin-1")
        lower = name.lower()
        if (
            lower == "host"
            or lower in HOP_BY_HOP_HEADERS
            or lower in tokens
            or lower.startswith(FILE_SERVICE_HEADER_PREFIX)
        ):
            continue
        headers.append((name, raw_value.decode("latin-1")))
    return headers


def _copy_response_headers(response: httpx.Response) -> dict[str, str]:
    tokens = _connection_tokens(response.headers.get_list("connection"))
    headers: dict[str, str] = {}
    for name, value in response.headers.multi_items():
        lower = name.lower()
        if (
            lower in HOP_BY_HOP_HEADERS
            or lower in tokens
            or lower.startswith(FILE_SERVICE_HEADER_PREFIX)
        ):
            continue
        headers[name] = value
    return headers


def _raw_target(request: Request) -> str:
    raw_path = request.scope.get("raw_path")
    if raw_path:
        path = raw_path.decode("latin-1")
    else:
        path = request.url.path
    raw_query = request.scope.get("query_string") or b""
    query = raw_query.decode("latin-1")
    return f"{path}?{query}" if query else path


def _has_request_body(request: Request) -> bool:
    if request.headers.getlist("transfer-encoding"):
        return True
    content_length = request.headers.get("content-length")
    return bool(content_length and content_length.strip() not in {"", "0"})


async def _read_limited_body(request: Request) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            declared = int(content_length.strip())
        except ValueError:
            declared = 0
        if declared > MAX_JSON_BODY_BYTES:
            raise RelayAuthError(413, "Request body is too large")
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_JSON_BODY_BYTES:
            raise RelayAuthError(413, "Request body is too large")
        chunks.append(chunk)
    return b"".join(chunks)


def _upstream_url(target: ResolvedNode, path_and_query: str) -> str:
    return f"http://{target.private_ip}:{FILE_SERVICE_PORT}{path_and_query}"


async def _resolve_target(request: Request, user_id: int, *, force: bool = False) -> ResolvedNode:
    resolver: NodeResolver = request.app.state.resolver
    try:
        instance_id, region = await asyncio.to_thread(lookup_default_ec2, user_id)
        return await asyncio.to_thread(resolver.resolve, instance_id, region, force=force)
    except NodeLookupError:
        raise
    except Exception as exc:
        logger.warning("file_relay: resolve failed user={} error={}", user_id, type(exc).__name__)
        raise NodeUnavailable() from exc


async def _open_upstream(
    request: Request,
    target: ResolvedNode,
    path_and_query: str,
    headers: list[tuple[str, str]],
    body: Optional[bytes],
    has_body: bool,
) -> httpx.Response:
    http: httpx.AsyncClient = request.app.state.http
    upstream_request = http.build_request(
        request.method,
        _upstream_url(target, path_and_query),
        headers=headers,
        content=body if body is not None else (request.stream() if has_body else None),
    )
    return await http.send(upstream_request, stream=True)


async def _stream_body(upstream: httpx.Response):
    try:
        async for chunk in upstream.aiter_raw():
            if chunk:
                yield chunk
    finally:
        await upstream.aclose()


async def _collect_upstream(
    upstream: httpx.Response,
) -> tuple[int, dict[str, str], bytes, Optional[str]]:
    headers = _copy_response_headers(upstream)
    result = upstream.headers.get(UPLOAD_RESULT_HEADER)
    status_code = upstream.status_code
    try:
        content = await upstream.aread()
    finally:
        await upstream.aclose()
    return status_code, headers, content, result


async def _finish_upload(user_id: int, upload_ctx: dict, result: str):
    uploads = _upload_job_service()
    normalized = result if result in VALID_UPLOAD_RESULTS else "error"
    await asyncio.to_thread(
        uploads.finish_placement,
        user_id,
        upload_ctx["upload_id"],
        upload_ctx["lease_token"],
        normalized,
    )


async def _abort_upload(user_id: int, upload_ctx: Optional[dict]) -> None:
    if not upload_ctx:
        return
    try:
        await _finish_upload(user_id, upload_ctx, "error")
    except Exception as exc:
        logger.warning(
            "file_relay: abort upload state failed upload={} error={}",
            upload_ctx.get("upload_id"),
            type(exc).__name__,
        )


def _upload_context(row: dict, lease_token: str) -> dict:
    return {
        "upload_id": row["upload_id"],
        "lease_token": lease_token,
        "dest_dir": row["dest_dir"],
        "filename": row["filename"],
        "size_bytes": row["size_bytes"],
        "expected_checksum_sha256_b64": row["expected_checksum_sha256_b64"],
        "overwrite_ack": bool(row["overwrite_ack"]),
        "work_dir": row["work_dir"] or "",
    }


async def _check_rename_notes(
    user_id: int, body: bytes, work_dir: Optional[str]
) -> Optional[JSONResponse]:
    content_key = content_key_from_body(body, work_dir)
    if not content_key:
        return None
    try:
        blocking = await asyncio.to_thread(list_notes_at_path, user_id, content_key)
    except Exception:
        logger.exception("file_relay: note guard lookup failed")
        return JSONResponse(status_code=503, content={"detail": "Unable to check note references"})
    if not blocking:
        return None
    return JSONResponse(status_code=409, content={"detail": rename_blocked_detail(blocking)})


@app.api_route("/api/module/file/{rest:path}", methods=ALLOWED_METHODS)
async def relay_file(request: Request, rest: str):
    path = request.url.path
    if not path.startswith("/api/module/file/"):
        return JSONResponse(status_code=404, content={"detail": "Not found"})

    body: Optional[bytes] = None
    try:
        if request.method == "POST" and path in JSON_BODY_PATHS:
            body = await _read_limited_body(request)
        auth = await authenticate(request, path=path, body=body)
    except RelayAuthError as exc:
        return JSONResponse(status_code=exc.status_code, content=exc.response_content())

    user_id = auth.user_id
    try:
        target = await _resolve_target(request, user_id)
    except NodeLookupError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    if auth.instance is not None and auth.instance != target.instance_id:
        return JSONResponse(status_code=403, content={"detail": "The upload authorization is invalid."})

    upload_ctx: Optional[dict] = None
    if auth.upload is not None:
        uploads = _upload_job_service()
        try:
            row, lease_token = await asyncio.to_thread(uploads.begin_upload, auth.upload)
        except uploads.UploadError as exc:
            return JSONResponse(status_code=exc.status_code, content={"detail": str(exc)})
        except Exception as exc:
            logger.warning("file_relay: upload claim failed error={}", type(exc).__name__)
            return JSONResponse(status_code=503, content={"detail": "File uploads are unavailable."})
        if lease_token is None:
            return JSONResponse(content={"ok": True, "state": "saved"})
        upload_ctx = _upload_context(row, lease_token)

    try:
        if request.method == "POST" and path == RENAME_PATH and body is not None:
            blocked = await _check_rename_notes(
                user_id, body, request.query_params.get("work_dir")
            )
            if blocked is not None:
                return blocked
    except Exception:
        await _abort_upload(user_id, upload_ctx)
        raise

    delete_content_key: Optional[str] = None
    if request.method == "POST" and path == DELETE_PATH and body is not None:
        delete_content_key = content_key_from_body(
            body, request.query_params.get("work_dir")
        )

    context_payload = {
        "user": user_id,
        "email": auth.email,
        "instance": target.instance_id,
        "method": request.method.upper(),
        "path": path,
    }
    if auth.photo is not None:
        context_payload["photo"] = auth.photo
    if upload_ctx is not None:
        context_payload["upload"] = upload_ctx
    try:
        context_token = sign_file_context(context_payload)
    except FileContextError as exc:
        await _abort_upload(user_id, upload_ctx)
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    path_and_query = _raw_target(request)
    headers = _copy_request_headers(request)
    headers.append((FILE_CONTEXT_HEADER, context_token))
    has_body = body is not None or _has_request_body(request)
    can_retry = body is not None or not has_body

    upstream: Optional[httpx.Response] = None
    try:
        upstream = await _open_upstream(request, target, path_and_query, headers, body, has_body)
    except httpx.TransportError as exc:
        logger.warning(
            "file_relay: upstream unreachable user={} instance={} error={}",
            user_id,
            target.instance_id,
            type(exc).__name__,
        )
        request.app.state.resolver.invalidate(target.instance_id)
        if can_retry:
            try:
                fresh = await _resolve_target(request, user_id, force=True)
            except NodeLookupError as resolve_exc:
                await _abort_upload(user_id, upload_ctx)
                return JSONResponse(
                    status_code=resolve_exc.status_code,
                    content={"detail": resolve_exc.detail},
                )
            if fresh.private_ip != target.private_ip:
                try:
                    upstream = await _open_upstream(
                        request, fresh, path_and_query, headers, body, has_body
                    )
                except Exception as retry_exc:
                    logger.warning(
                        "file_relay: retry unreachable user={} instance={} error={}",
                        user_id,
                        fresh.instance_id,
                        type(retry_exc).__name__,
                    )
                    request.app.state.resolver.invalidate(fresh.instance_id)
        if upstream is None:
            await _abort_upload(user_id, upload_ctx)
            return JSONResponse(status_code=503, content={"detail": "Default node is unavailable"})
    except Exception as exc:
        logger.warning(
            "file_relay: upstream request failed user={} instance={} error={}",
            user_id,
            target.instance_id,
            type(exc).__name__,
        )
        request.app.state.resolver.invalidate(target.instance_id)
        await _abort_upload(user_id, upload_ctx)
        return JSONResponse(status_code=503, content={"detail": "Default node is unavailable"})

    if upload_ctx is not None:
        try:
            status_code, response_headers, content, result = await _collect_upstream(upstream)
        except Exception as exc:
            logger.warning(
                "file_relay: upload response failed user={} error={}",
                user_id,
                type(exc).__name__,
            )
            await _abort_upload(user_id, upload_ctx)
            return JSONResponse(status_code=503, content={"detail": "Default node is unavailable"})
        try:
            await _finish_upload(user_id, upload_ctx, result or "error")
        except Exception as exc:
            uploads = _upload_job_service()
            logger.warning(
                "file_relay: upload finish failed upload={} error={}",
                upload_ctx.get("upload_id"),
                type(exc).__name__,
            )
            return JSONResponse(status_code=503, content={"detail": uploads.DID_NOT_FINISH})
        return Response(content=content, status_code=status_code, headers=response_headers)

    if delete_content_key:
        try:
            status_code, response_headers, content, _result = await _collect_upstream(upstream)
        except Exception as exc:
            logger.warning(
                "file_relay: delete response failed user={} error={}",
                user_id,
                type(exc).__name__,
            )
            return JSONResponse(status_code=503, content={"detail": "Default node is unavailable"})
        if 200 <= status_code < 300:
            try:
                await asyncio.to_thread(cleanup_notes_after_delete, user_id, delete_content_key)
            except Exception:
                logger.exception("file_relay: note cleanup failed")
        return Response(content=content, status_code=status_code, headers=response_headers)

    return StreamingResponse(
        _stream_body(upstream),
        status_code=upstream.status_code,
        headers=_copy_response_headers(upstream),
    )
