"""FastAPI app for the EC2-local file service (todo 5087, 5124).

Mounted behind the control-plane file relay on port 8080. A tenant node has no
database credentials and trusts only the control-plane signed request context,
which binds the verified user, request method/path, and local EC2 instance id.
A developer default node may additionally keep direct DB mode: when no signed
context is present it falls back to the host ``AuthMiddleware`` JWT + admission
path, and the legacy signed photo/upload routes verify their own tokens.
"""

from __future__ import annotations

import os
import time

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from api.file_service.routes import photo_router, router as file_router
from api.file_service.routes import signed_upload_router
from api.responses import UnicodeJSONResponse
from api.util.file_context import (
    FILE_CONTEXT_HEADER,
    FileContextError,
    verify_file_context,
)


def _data_mode() -> str:
    explicit = (os.environ.get("Y_AGENT_FILE_SERVICE_DATA_MODE") or "").strip().lower()
    if explicit in {"signed", "database"}:
        return explicit
    has_db = bool(os.environ.get("DATABASE_URL")) and bool(os.environ.get("JWT_SECRET_KEY"))
    return "database" if has_db else "signed"


def _database_fallback_enabled() -> bool:
    if _data_mode() != "database":
        return False
    return bool(os.environ.get("DATABASE_URL")) and bool(os.environ.get("JWT_SECRET_KEY"))


class FileServiceContextMiddleware(BaseHTTPMiddleware):
    """Verify the control-plane context (or allow the direct-DB fallback)."""

    async def dispatch(self, request, call_next):
        path = request.url.path
        if path == "/health" or not path.startswith("/api/module/file/"):
            return await call_next(request)
        if request.method == "OPTIONS":
            return await call_next(request)
        header = request.headers.get(FILE_CONTEXT_HEADER)
        if header:
            local_instance = (os.environ.get("Y_AGENT_FILE_SERVICE_INSTANCE_ID") or "").strip()
            if not local_instance:
                return JSONResponse(
                    status_code=503,
                    content={"detail": "File service instance id is not configured"},
                )
            try:
                payload = verify_file_context(
                    header,
                    method=request.method,
                    path=path,
                    local_instance=local_instance,
                )
            except FileContextError as exc:
                return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
            request.state.file_context = payload
            request.state.user_id = payload["user"]
            request.state.email = payload.get("email") or ""
            return await call_next(request)
        if not _database_fallback_enabled():
            return JSONResponse(
                status_code=401,
                content={"detail": "Missing or invalid internal file context"},
            )
        return await call_next(request)


class FileServiceMiddleware(BaseHTTPMiddleware):
    """Host auth middleware for direct-DB mode plus timing header stages."""

    async def dispatch(self, request, call_next):
        started = time.perf_counter()
        marks: dict[str, float] = {}

        async def timed_call_next(req):
            marks["handler_start"] = time.perf_counter()
            response = await call_next(req)
            marks["handler_end"] = time.perf_counter()
            return response

        if getattr(request.state, "file_context", None) is not None:
            response = await timed_call_next(request)
        else:
            from api.middleware.auth import verify_jwt_and_admission

            rejected = await verify_jwt_and_admission(request)
            if rejected is not None:
                response = rejected
            else:
                response = await timed_call_next(request)

        finished = time.perf_counter()
        segments = getattr(request.state, "timing_segments", None)
        if not isinstance(segments, dict):
            segments = {}
        handler_start = marks.get("handler_start")
        handler_end = marks.get("handler_end", finished)
        if handler_start is not None:
            auth_ms = (handler_start - started) * 1000.0
            handler_ms = (handler_end - handler_start) * 1000.0
        else:
            auth_ms = (finished - started) * 1000.0
            handler_ms = 0.0
        header = ";".join(
            [
                f"auth={auth_ms:.1f}",
                f"handler={handler_ms:.1f}",
                f"fs={segments.get('fs', 0.0):.1f}",
                f"note={segments.get('note', 0.0):.1f}",
                f"total={(finished - started) * 1000.0:.1f}",
            ]
        )
        response.headers["X-File-Service-Timing"] = header
        return response


_inner_app = FastAPI(
    title="y-agent EC2 file service",
    default_response_class=UnicodeJSONResponse,
)
_inner_app.include_router(file_router)
_authed_app = FileServiceMiddleware(_inner_app)

app = FastAPI(
    title="y-agent EC2 file service",
    default_response_class=UnicodeJSONResponse,
)


@app.get("/health")
async def health():
    return {"status": "ok"}


# Signed photo and upload routes authenticate with the control-plane context (or
# their shared HMAC tokens in direct-DB mode), so they skip the JWT middleware.
app.include_router(photo_router)
app.include_router(signed_upload_router)
app.mount("/", _authed_app)

app.add_middleware(FileServiceContextMiddleware)

# API latency rows are database-backed; tenant signed-mode nodes skip capture.
if _data_mode() == "database" and os.environ.get("DATABASE_URL"):
    from api.middleware.api_latency import ApiLatencyMiddleware

    app.add_middleware(
        ApiLatencyMiddleware,
        routes=lambda: [*_inner_app.routes, *photo_router.routes, *signed_upload_router.routes],
        module_slug="file",
    )
