"""FastAPI app for the EC2-local file service (todo 5087).

Mounted behind the CloudFront VPC origin on port 8080. Reuses the host
``AuthMiddleware`` (HS256 JWT + per-request DB admission) for every
``/api/module/file/*`` route and exposes unauthenticated ``/health`` for the
install/readiness check.

Runtime environment comes from the systemd EnvironmentFile; like the rest of
the API, importing storage loads the repository ``.env`` via ``load_dotenv()``
(override=False), so explicit EnvironmentFile values always win.
"""

import time

from fastapi import FastAPI

from api.file_service.routes import photo_router, router as file_router
from api.file_service.routes import signed_upload_router
from api.middleware.api_latency import ApiLatencyMiddleware
from api.middleware.auth import AuthMiddleware
from api.responses import UnicodeJSONResponse


class FileServiceMiddleware(AuthMiddleware):
    """Host auth middleware plus ``X-File-Service-Timing`` stage timings."""

    async def dispatch(self, request, call_next):
        started = time.perf_counter()
        marks: dict[str, float] = {}

        async def timed_call_next(req):
            marks["handler_start"] = time.perf_counter()
            response = await call_next(req)
            marks["handler_end"] = time.perf_counter()
            return response

        response = await super().dispatch(request, timed_call_next)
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


# Signed photo and upload routes authenticate with HMAC tokens/headers instead
# of the host JWTAuthMiddleware, so they are mounted before the authed app
# (todo 5103).
app.include_router(photo_router)
app.include_router(signed_upload_router)
app.mount("/", _authed_app)

# Added last so it is outermost, including auth failures and unmatched paths.
app.add_middleware(
    ApiLatencyMiddleware,
    routes=lambda: [*_inner_app.routes, *photo_router.routes, *signed_upload_router.routes],
    module_slug="file",
)
