"""Control-plane file relay for ``/api/module/file/*`` (todo 5115).

CloudFront sends the single file behavior to ``ControlPlaneOrigin`` (nginx on
port 8080); nginx forwards ``^~ /api/module/file/`` here. The relay reads an
unverified routing hint, resolves that user's default EC2 node to its private
address, and streams the request/response to that node's file service on port
8080. The node keeps its JWT/HMAC verification, admission, and default-node
instance binding; the relay never verifies tokens, buffers file bodies, or
logs tokens, queries, or Authorization headers.
"""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from loguru import logger

from api.file_relay.hints import extract_user_id
from api.file_relay.nodes import (
    FILE_SERVICE_PORT,
    NodeLookupError,
    NodeResolver,
    NodeUnavailable,
    ResolvedNode,
    lookup_default_ec2,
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
CONNECT_TIMEOUT_SECONDS = float(os.environ.get("Y_AGENT_FILE_RELAY_CONNECT_TIMEOUT_SECONDS", "2"))
READ_TIMEOUT_SECONDS = float(os.environ.get("Y_AGENT_FILE_RELAY_READ_TIMEOUT_SECONDS", "120"))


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
        if lower == "host" or lower in HOP_BY_HOP_HEADERS or lower in tokens:
            continue
        headers.append((name, raw_value.decode("latin-1")))
    return headers


def _copy_response_headers(response: httpx.Response) -> dict[str, str]:
    tokens = _connection_tokens(response.headers.get_list("connection"))
    headers: dict[str, str] = {}
    for name, value in response.headers.multi_items():
        lower = name.lower()
        if lower in HOP_BY_HOP_HEADERS or lower in tokens:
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
    has_body: bool,
) -> httpx.Response:
    http: httpx.AsyncClient = request.app.state.http
    upstream_request = http.build_request(
        request.method,
        _upstream_url(target, path_and_query),
        headers=headers,
        content=request.stream() if has_body else None,
    )
    return await http.send(upstream_request, stream=True)


async def _stream_body(upstream: httpx.Response):
    try:
        async for chunk in upstream.aiter_raw():
            if chunk:
                yield chunk
    finally:
        await upstream.aclose()


@app.api_route("/api/module/file/{rest:path}", methods=ALLOWED_METHODS)
async def relay_file(request: Request, rest: str):
    user_id = extract_user_id(request.headers, request.query_params)
    if user_id is None:
        return JSONResponse(status_code=401, content={"detail": "Missing file routing hint"})

    path_and_query = _raw_target(request)
    if not path_and_query.startswith("/api/module/file/"):
        return JSONResponse(status_code=404, content={"detail": "Not found"})

    try:
        target = await _resolve_target(request, user_id)
    except NodeLookupError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    headers = _copy_request_headers(request)
    has_body = _has_request_body(request)
    try:
        upstream = await _open_upstream(request, target, path_and_query, headers, has_body)
    except httpx.TransportError as exc:
        logger.warning(
            "file_relay: upstream unreachable user={} instance={} error={}",
            user_id,
            target.instance_id,
            type(exc).__name__,
        )
        request.app.state.resolver.invalidate(target.instance_id)
        upstream = None
        if not has_body:
            try:
                fresh = await _resolve_target(request, user_id, force=True)
            except NodeLookupError as resolve_exc:
                return JSONResponse(
                    status_code=resolve_exc.status_code,
                    content={"detail": resolve_exc.detail},
                )
            if fresh.private_ip != target.private_ip:
                try:
                    upstream = await _open_upstream(request, fresh, path_and_query, headers, has_body)
                except httpx.TransportError as retry_exc:
                    logger.warning(
                        "file_relay: retry unreachable user={} instance={} error={}",
                        user_id,
                        fresh.instance_id,
                        type(retry_exc).__name__,
                    )
                    request.app.state.resolver.invalidate(fresh.instance_id)
        if upstream is None:
            return JSONResponse(status_code=503, content={"detail": "Default node is unavailable"})

    return StreamingResponse(
        _stream_body(upstream),
        status_code=upstream.status_code,
        headers=_copy_response_headers(upstream),
    )
