"""module controller (todo 2412 origin, renamed under todo 3020 phase 1;
phase 3 adds dual-half publish for UI + API bundles; phase 4 adds the schema
preflight below).

The API owns the bundle write: the CLI builds locally and POSTs bytes, the
server recomputes sha256 (the client's claimed hash is never trusted) and
writes the content-addressed object under the module/ prefix. When
Y_AGENT_S3_BUCKET is unset (local dev) bundles are written to a local
directory with the same keys.

Publish order is verify-ownership -> recompute hashes of both halves ->
[api half: import through the request-path loader, preflight declared
entities against information_schema] -> write bundle bytes -> insert one
version row spanning both halves. The key is content-addressed so an
orphaned object is harmless, whereas an orphaned active pointer is a broken
panel. The preflight import (D7) is the one place module Python is executed
outside a real request: it is the exact loader path
`api.module_runtime.loader.load_active_module` will use once the version row
exists, so a publish that passes it is guaranteed to load at request time
too, and a failure moves neither the bundle bytes nor the active pointer.
"""

import asyncio
import hashlib
import os
import re
from pathlib import Path
from typing import Annotated, Optional

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel

from api.module_runtime.errors import ModuleRuntimeError
from api.module_runtime.loader import evict_package, import_candidate_for_preflight, package_name_for
from api.module_runtime.preflight import SchemaPreflightError, check_metadata_against_database
from storage.database.base import get_engine
from storage.dto.module import Module
from storage.dto.module_version import ModuleVersion
from storage.service import module as module_service
from storage.service.module_icon import normalize_module_icon

router = APIRouter(prefix="/module")

S3_BUCKET = os.environ.get("Y_AGENT_S3_BUCKET", "")
_S3_CLIENT = None


def _s3_client():
    """Reuse one boto3 S3 client per process (todo 3579)."""
    global _S3_CLIENT
    if _S3_CLIENT is None:
        import boto3

        _S3_CLIENT = boto3.client("s3")
    return _S3_CLIENT


def _get_user_id(request: Request) -> int:
    return request.state.user_id


def default_owner_user_id() -> Optional[int]:
    """The single explicitly trusted account allowed to manage and execute
    modules. Auth is multi-user and invite-gated, so module Python (arbitrary
    code executed in-process under the API's DB/AWS identity) must never be
    publishable or dispatchable to a merely-authenticated account (review
    finding 1).

    The trusted principal is configured explicitly via
    `Y_AGENT_MODULE_MAINTAINER_USER_ID`, holding the account's public string
    `user_id` (never the internal integer PK, per the ID convention) so the
    setting is portable across databases. It is deliberately *not*
    `storage.service.user.get_default_user_id()` — that resolves (and can
    create) a synthetic "default" bootstrap row, an account distinct from
    whichever real account actually owns module rows.

    Returns None when unset or when the configured user_id does not resolve
    to a row. Callers must fail closed on None (deny), never treat it as
    "any user_id is fine".
    """
    from storage.service.user import get_module_maintainer_user_id

    return get_module_maintainer_user_id()


SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
DISPATCH_SCOPES = {"maintainer", "authenticated"}
VALID_SURFACES = {"panel", "detail", "shell"}

# Upper bound on a single uploaded half, guarding the API process from
# unbounded buffers (review finding 3, tightened under todo 5232). Generous
# for real bundles; the API zip is also validated member-by-member at load
# time before extraction.
MAX_UPLOAD_BYTES = 20 * 1024 * 1024

# D13: management endpoints below live on this router (registered before the
# raw-ASGI module dispatcher mounted at /api/module), so a slug matching one
# of these names would collide with a management route.
RESERVED_SLUGS = {
    "create", "list", "versions", "publish", "rollback", "activate",
    "enable", "disable", "delete", "bundle", "schema-sql",
}


def _validate_ui_surfaces(raw: str) -> str:
    """Normalize + validate a comma list against VALID_SURFACES (V1).

    Dedupes while preserving order and rejects an empty or out-of-set list,
    the same shape as the `dispatch_scope` membership check above.
    """
    tokens = [t.strip() for t in (raw or "").split(",") if t.strip()]
    if not tokens or any(t not in VALID_SURFACES for t in tokens):
        raise HTTPException(
            status_code=400,
            detail="ui_surfaces must be a comma list drawn from 'panel', 'detail', 'shell'",
        )
    seen: list[str] = []
    for t in tokens:
        if t not in seen:
            seen.append(t)
    return ",".join(seen)


class CreateRequest(BaseModel):
    slug: str


class RollbackRequest(BaseModel):
    module_id: Optional[str] = None
    slug: Optional[str] = None
    # The version the caller saw fail. When given, the rollback is refused
    # with 409 if the active pointer has since moved (see
    # module.RollbackConflictError) instead of demoting whatever version
    # is active now.
    from_version_id: Optional[str] = None


class ActivateRequest(BaseModel):
    module_id: Optional[str] = None
    slug: Optional[str] = None
    version_no: int


class EnableRequest(BaseModel):
    module_id: Optional[str] = None
    slug: Optional[str] = None
    enabled: bool


class DeleteRequest(BaseModel):
    module_id: Optional[str] = None
    slug: Optional[str] = None


def _bundle_dir() -> Path:
    return Path(
        os.environ.get(
            "Y_AGENT_MODULE_BUNDLE_DIR",
            str(Path.home() / ".y-agent" / "ui-bundles"),
        )
    )


def _write_bundle(storage_key: str, content: bytes, *, content_type: str = "text/javascript") -> None:
    if S3_BUCKET:
        _s3_client().put_object(
            Bucket=S3_BUCKET,
            Key=storage_key,
            Body=content,
            ContentType=content_type,
        )
        return
    base = _bundle_dir().resolve()
    path = (base / storage_key).resolve()
    if base != path and base not in path.parents:
        raise HTTPException(status_code=400, detail="Invalid storage key")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def _read_bundle(storage_key: str) -> bytes:
    if S3_BUCKET:
        from botocore.exceptions import ClientError

        try:
            obj = _s3_client().get_object(Bucket=S3_BUCKET, Key=storage_key)
            return obj["Body"].read()
        except ClientError as exc:
            raise HTTPException(status_code=404, detail="Bundle not found") from exc
    path = _bundle_dir() / storage_key
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Bundle not found")
    return path.read_bytes()


def _delete_bundle(storage_key: str) -> None:
    """Best-effort: called after the owning rows are already gone, so a
    failure here just orphans bytes rather than leaving a broken row."""
    if S3_BUCKET:
        try:
            _s3_client().delete_object(Bucket=S3_BUCKET, Key=storage_key)
        except Exception:
            # Anything (ClientError, a BotoCoreError, a credential failure)
            # must stay best-effort: the rows are already gone, so raising
            # here would turn an already-successful delete into a 500.
            pass
        return
    base = _bundle_dir().resolve()
    path = (base / storage_key).resolve()
    if base != path and base not in path.parents:
        return
    try:
        path.unlink()
    except OSError:
        pass


def _resolve_module(user_id: int, module_id: Optional[str], slug: Optional[str]) -> Module:
    """Pointer-move endpoints accept either module_id or slug so the CLI
    avoids a /list round trip."""
    if module_id:
        module = module_service.get_module(user_id, module_id)
    elif slug:
        module = module_service.get_module_by_slug(user_id, slug)
    else:
        raise HTTPException(status_code=400, detail="module_id or slug is required")
    if not module:
        raise HTTPException(status_code=404, detail="Module not found")
    return module


def _run_api_preflight(slug: str, api_content: bytes, min_backend_version, api_actual: str) -> None:
    candidate_package_name = package_name_for(slug, api_actual)
    preflight_succeeded = False
    try:
        _pkg_name, _router, entities_metadata = import_candidate_for_preflight(
            slug, api_content, min_backend_version
        )
        if entities_metadata is not None:
            check_metadata_against_database(slug, entities_metadata, get_engine())
        preflight_succeeded = True
    finally:
        if not preflight_succeeded:
            evict_package(candidate_package_name)


@router.post("/create")
def create_module(req: CreateRequest, request: Request):
    """Mint a module row. Idempotent by slug, so a re-run of `y module create` is safe."""
    user_id = _get_user_id(request)
    if not SLUG_RE.match(req.slug):
        raise HTTPException(status_code=400, detail="Invalid slug")
    if req.slug in RESERVED_SLUGS:
        raise HTTPException(status_code=400, detail="slug is reserved")
    module = module_service.create_module(user_id, req.slug)
    return module.to_dict()


def _public_active_version(active: ModuleVersion) -> dict:
    """Non-maintainer list projection: browser loader fields only.

    Omits ui_storage_key / api_storage_key / api_sha256 / source_digest (and
    other build internals). version_no and min_host_version are required by
    ArtifactVersionRef / ArtifactMount even though the review named only
    version_id / ui_sha256 / label / icon.
    """
    return {
        "version_id": active.version_id,
        "version_no": active.version_no,
        "ui_sha256": active.ui_sha256,
        "min_host_version": active.min_host_version,
        "ui_surfaces": active.ui_surfaces,
        "tag_carriers": active.to_dict()["tag_carriers"],
        "label": active.label,
        "label_zhs": active.label_zhs,
        "icon": active.icon,
    }


@router.get("/list")
def list_modules(request: Request, enabled_only: bool = Query(False)):
    """Maintainer modules plus enabled authenticated-scoped modules for other users."""
    user_id = _get_user_id(request)
    owner_id = default_owner_user_id()
    if owner_id is None:
        return []

    is_maintainer = user_id == owner_id
    modules = module_service.list_modules_with_active_versions(
        owner_id, enabled_only=enabled_only if is_maintainer else True
    )
    result = []
    for module, active in modules:
        if not is_maintainer and (
            active is None or active.dispatch_scope != "authenticated"
        ):
            continue
        data = module.to_dict()
        if active is None:
            data["active_version"] = None
        elif is_maintainer:
            data["active_version"] = active.to_dict()
        else:
            data["active_version"] = _public_active_version(active)
        result.append(data)
    return result


@router.get("/versions")
def list_versions(
    request: Request,
    module_id: Optional[str] = Query(None),
    slug: Optional[str] = Query(None),
):
    user_id = _get_user_id(request)
    module = _resolve_module(user_id, module_id, slug)
    versions = module_service.list_versions(user_id, module.module_id)
    return [v.to_dict() for v in versions]


def _is_upload(value) -> bool:
    """True when value is a real UploadFile (not a File() default sentinel)."""
    return value is not None and hasattr(value, "read") and callable(value.read)


def validate_upload_bytes(content: bytes, label: str) -> None:
    """Reject an uploaded bundle half over MAX_UPLOAD_BYTES (shared, DB-free)."""
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=400,
            detail=f"{label} exceeds the {MAX_UPLOAD_BYTES} byte upload limit",
        )


async def _read_limited_upload(upload: UploadFile, label: str) -> bytes:
    """Read at most MAX_UPLOAD_BYTES + 1 bytes so an oversized upload is rejected
    before the full body is buffered in memory."""
    content = await upload.read(MAX_UPLOAD_BYTES + 1)
    validate_upload_bytes(content, label)
    return content


@router.post("/publish")
async def publish(
    request: Request,
    file: Annotated[Optional[UploadFile], File()] = None,
    module_id: str = Form(...),
    sha256: Optional[str] = Form(None),
    api_file: Annotated[Optional[UploadFile], File()] = None,
    api_sha256: Optional[str] = Form(None),
    label: Optional[str] = Form(None),
    label_zhs: Optional[str] = Form(None),
    icon: Optional[str] = Form(None),
    min_host_version: int = Form(1),
    min_backend_version: Optional[int] = Form(None),
    dispatch_scope: str = Form("maintainer"),
    ui_surfaces: str = Form("panel"),
    source_digest: Optional[str] = Form(None),
    description: Optional[str] = Form(None),
    trace_id: Optional[str] = Form(None),
    activate: bool = Form(True),
    tag_carriers: str = Form("[]"),
    source_commit: Optional[str] = Form(None),
):
    """Publish one version spanning the UI half, the API half, or both.

    At least one half is required. Each supplied half is hash-checked
    server-side; both land under content-addressed keys; a single
    module_version row records them together so the active pointer can never
    point at halves from different publishes (PRD atomicity).
    """
    user_id = _get_user_id(request)
    owner_id = default_owner_user_id()
    if owner_id is None or user_id != owner_id:
        raise HTTPException(
            status_code=403,
            detail="module publishing is restricted to the maintainer account",
        )
    # Ownership check must precede the bundle write: storage_key is built from
    # the client-supplied module_id.
    module = await asyncio.to_thread(module_service.get_module, user_id, module_id)
    if not module:
        raise HTTPException(status_code=404, detail="Module not found")
    # D13 / phase 1.3: a reserved slug can only collide with the management
    # routes once the dispatcher is mounted, but a row can predate that
    # (migrated, or created before reservation), so publish must also refuse
    # it, not just create.
    if module.slug in RESERVED_SLUGS:
        raise HTTPException(status_code=400, detail="slug is reserved")
    if isinstance(description, str) and len(description) > 200:
        raise HTTPException(status_code=400, detail="description must be at most 200 characters")
    candidate_trace_id = trace_id.strip() if isinstance(trace_id, str) else None
    if candidate_trace_id and len(candidate_trace_id) > 64:
        raise HTTPException(status_code=400, detail="trace_id must be at most 64 characters")
    candidate_trace_id = candidate_trace_id or None
    # Shape only (todo 3886). The API has no GitHub token, so it cannot prove
    # this SHA is origin/main. Missing or malformed values fail before any
    # bundle write. The CLI is the provenance boundary.
    if not isinstance(source_commit, str) or not re.fullmatch(r"[0-9a-f]{40}", source_commit):
        raise HTTPException(
            status_code=400,
            detail="source_commit must be a 40-character lowercase hex SHA",
        )
    candidate_dispatch_scope = (
        dispatch_scope if isinstance(dispatch_scope, str) else "maintainer"
    )
    if candidate_dispatch_scope not in DISPATCH_SCOPES:
        raise HTTPException(
            status_code=400,
            detail="dispatch_scope must be 'maintainer' or 'authenticated'",
        )
    candidate_ui_surfaces = _validate_ui_surfaces(
        ui_surfaces if isinstance(ui_surfaces, str) else "panel"
    )
    from storage.service.module_carrier import CarrierConflict, dump_tag_carriers, parse_tag_carriers

    try:
        candidate_tag_carriers = dump_tag_carriers(parse_tag_carriers(
            tag_carriers if isinstance(tag_carriers, str) else "[]"
        ))
    except CarrierConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if icon is not None:
        try:
            icon = normalize_module_icon(icon)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # File(None) defaults are not None when the endpoint is invoked directly
    # (unit tests); only treat values that actually look like UploadFile.
    ui_upload = file if _is_upload(file) else None
    api_upload = api_file if _is_upload(api_file) else None

    ui_content: Optional[bytes] = None
    ui_actual: Optional[str] = None
    ui_storage_key: Optional[str] = None
    if ui_upload is not None:
        ui_content = await _read_limited_upload(ui_upload, "UI bundle")
        if not ui_content:
            # Empty upload is treated as "no UI half" only when the client also
            # omitted sha256; a claimed hash for empty bytes is still checked.
            if sha256:
                ui_actual = hashlib.sha256(ui_content).hexdigest()
                if ui_actual != sha256.strip().lower():
                    raise HTTPException(status_code=400, detail="sha256 mismatch")
            else:
                ui_content = None
        else:
            if not sha256:
                raise HTTPException(status_code=400, detail="sha256 is required when file is provided")
            ui_actual = hashlib.sha256(ui_content).hexdigest()
            if ui_actual != sha256.strip().lower():
                raise HTTPException(status_code=400, detail="sha256 mismatch")
            ui_storage_key = f"module/{module_id}/{ui_actual}.js"

    api_content: Optional[bytes] = None
    api_actual: Optional[str] = None
    api_storage_key: Optional[str] = None
    if api_upload is not None:
        api_content = await _read_limited_upload(api_upload, "API bundle")
        if not api_content:
            if api_sha256:
                api_actual = hashlib.sha256(api_content).hexdigest()
                if api_actual != api_sha256.strip().lower():
                    raise HTTPException(status_code=400, detail="api_sha256 mismatch")
            else:
                api_content = None
        else:
            if not api_sha256:
                raise HTTPException(
                    status_code=400, detail="api_sha256 is required when api_file is provided"
                )
            api_actual = hashlib.sha256(api_content).hexdigest()
            if api_actual != api_sha256.strip().lower():
                raise HTTPException(status_code=400, detail="api_sha256 mismatch")
            api_storage_key = f"module/{module_id}/{api_actual}.api.zip"

    if ui_content is None and api_content is None:
        raise HTTPException(
            status_code=400,
            detail="at least one of file (UI) or api_file (API) is required",
        )

    # Phase 4 (D7): when an API half is uploaded, import it through the exact
    # loader path load_active_module will later use for the same content hash,
    # and — if the module declares entities — preflight their metadata against
    # information_schema. Both checks run before either bundle is written or
    # the version row exists, so a failure here moves nothing.
    if api_content is not None:
        candidate_min_backend_version = (
            min_backend_version if isinstance(min_backend_version, int) else None
        )
        try:
            await asyncio.to_thread(
                _run_api_preflight,
                module.slug, api_content, candidate_min_backend_version, api_actual,
            )
        except ModuleRuntimeError as exc:
            raise HTTPException(status_code=400, detail=exc.detail()) from exc
        except SchemaPreflightError as exc:
            raise HTTPException(status_code=400, detail=exc.report) from exc

    # Write both halves before inserting the version row so a mid-write crash
    # leaves only orphan content-addressed objects (harmless).
    if ui_content is not None and ui_storage_key is not None:
        await asyncio.to_thread(
            _write_bundle, ui_storage_key, ui_content, content_type="text/javascript",
        )
    if api_content is not None and api_storage_key is not None:
        await asyncio.to_thread(
            _write_bundle, api_storage_key, api_content, content_type="application/zip",
        )

    try:
        version = await asyncio.to_thread(
            module_service.publish,
            user_id,
            module_id,
            ui_sha256=ui_actual,
            ui_storage_key=ui_storage_key,
            api_sha256=api_actual,
            api_storage_key=api_storage_key,
            label=label,
            label_zhs=label_zhs,
            icon=icon,
            min_host_version=min_host_version,
            min_backend_version=min_backend_version,
            dispatch_scope=candidate_dispatch_scope,
            ui_surfaces=candidate_ui_surfaces,
            source_digest=source_digest,
            description=description,
            trace_id=candidate_trace_id,
            activate=activate,
            tag_carriers=candidate_tag_carriers,
            source_commit=source_commit,
        )
    except CarrierConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not version:
        # Defence in depth; the ownership check above already covers this.
        raise HTTPException(status_code=404, detail="Module not found")
    return version.to_dict()


@router.post("/rollback")
def rollback(req: RollbackRequest, request: Request):
    user_id = _get_user_id(request)
    module = _resolve_module(user_id, req.module_id, req.slug)
    try:
        updated = module_service.rollback(user_id, module.module_id, from_version_id=req.from_version_id)
    except module_service.RollbackConflictError as exc:
        raise HTTPException(
            status_code=409,
            detail={"reason": "stale_version", "active_version_id": exc.active_version_id},
        ) from exc
    except Exception as exc:
        from storage.service.module_carrier import CarrierConflict
        if isinstance(exc, CarrierConflict):
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        raise
    if not updated:
        raise HTTPException(status_code=404, detail="Nothing to roll back to")
    return updated.to_dict()


@router.post("/activate")
def activate(req: ActivateRequest, request: Request):
    user_id = _get_user_id(request)
    module = _resolve_module(user_id, req.module_id, req.slug)
    from storage.service.module_carrier import CarrierConflict

    try:
        updated = module_service.activate(user_id, module.module_id, req.version_no)
    except CarrierConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not updated:
        raise HTTPException(status_code=404, detail="Version not found")
    return updated.to_dict()


@router.post("/enable")
def set_enabled(req: EnableRequest, request: Request):
    user_id = _get_user_id(request)
    module = _resolve_module(user_id, req.module_id, req.slug)
    updated = module_service.set_enabled(user_id, module.module_id, req.enabled)
    if not updated:
        raise HTTPException(status_code=404, detail="Module not found")
    return updated.to_dict()


@router.post("/delete")
def delete_module(req: DeleteRequest, request: Request):
    """Hard-delete a module and all of its versions, then clean up bundle bytes.

    storage.service.module.delete_module removes the module and every version
    row in ONE database transaction (so their lookup keys can never be erased
    by a failure between two transactions, review finding 5), returning both
    halves' storage keys and the version count. Bundle cleanup runs after the
    commit and is best-effort: orphaned bytes after a successful row delete are
    acceptable and disappearing is not recoverable for their keys.
    """
    user_id = _get_user_id(request)
    module = _resolve_module(user_id, req.module_id, req.slug)
    result = module_service.delete_module(user_id, module.module_id)
    if result is None:
        # Defence in depth; the resolve above already covers this.
        raise HTTPException(status_code=404, detail="Module not found")
    for key in result.storage_keys:
        _delete_bundle(key)
    return {
        "module_id": module.module_id,
        "slug": module.slug,
        "deleted_versions": result.version_count,
        "storage_keys": result.storage_keys,
    }


@router.get("/bundle/{version_id}")
def get_bundle(version_id: str, request: Request):
    user_id = _get_user_id(request)
    owner_id = default_owner_user_id()
    if owner_id is None:
        raise HTTPException(status_code=404, detail="Version not found")
    version = module_service.get_version(owner_id, version_id)
    if not version or not version.ui_storage_key:
        raise HTTPException(status_code=404, detail="Version not found")
    if user_id != owner_id:
        module = module_service.get_module(owner_id, version.module_id)
        if (
            version.dispatch_scope != "authenticated"
            or module is None
            or not module.enabled
        ):
            raise HTTPException(status_code=404, detail="Version not found")
    content = _read_bundle(version.ui_storage_key)
    # Bundles are content-addressed and versions immutable, so cache forever.
    return Response(
        content=content,
        media_type="text/javascript",
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )
