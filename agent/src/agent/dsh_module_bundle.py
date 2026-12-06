"""Read the `agent` module's dsh overrides bundle from a worker process (todo 4598).

The dsh launch overrides live in the published `agent` module, but the worker
Lambda has only the storage and agent layers: it has no `api` package, so the
in-process module runtime (`api.module_runtime`) and the owner-bound
`published_module_json` surface are both unreachable there. What the worker
*does* have is the shared database (for the module's active version) and the
shared S3 bucket (where every published bundle already sits).

So this reads the immutable `module_version.api_zip` of the active version:
resolve the active version of one owner's module row, fetch its bundle bytes,
verify the recorded `api_sha256`, and lift `overrides/*` out of the zip. The
zip is never imported or executed — the module's Python code does not run on
this path, and only the `overrides/` resource files are read.

The gates the API-hosted path applies are repeated here, because this path is
one layer further from them:

* **Scope of the active version, never an implicit widening.** The maintainer
  reads their own `agent` row. Any other owner reads the maintainer's row only
  when that active version declared `dispatch_scope: authenticated` (todo
  4638), the same per-version scope the module HTTP dispatcher honors: the
  dispatcher also resolves the maintainer's version and then decides whether
  the caller may reach it.
* **Admitted caller.** A non-maintainer owner must still pass the deployment's
  admission check, so `authenticated` means "any signed-in admitted account",
  matching the API layer's authentication gate.
* **Owner scoped.** The owner's own row is read for `(user_id, "agent")`, and
  a non-maintainer read resolves only the maintainer's `(maintainer, "agent")`
  row, so a caller can never name another owner's bytes.
* **Immutable + verified.** The bundle is content-addressed, so a hash
  mismatch is a failed read, never a partially-trusted one.

Nothing here raises: every failure is `None`, and the caller launches on the
host-generated base patch (todo 4598 no-defaults decision).
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import zipfile
from typing import Any, Dict, Optional

from loguru import logger

# Where a published bundle keeps its override resources, and the prefix every
# entry must live under. The zip root also carries api.py / cli.py etc., which
# this path must not read.
OVERRIDES_PREFIX = "overrides/"
LAUNCH_MEMBER = OVERRIDES_PREFIX + "launch.yml"
MANIFEST_MEMBER = OVERRIDES_PREFIX + "manifest.json"

# A bundle is small by construction; these bound a malformed one before it is
# unzipped. The per-file caps in `dsh_overrides` still apply afterwards.
MAX_BUNDLE_BYTES = 16 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 4 * 1024 * 1024


class DshBundleUnavailable(Exception):
    """The module bundle cannot be read. Callers launch the base patch."""


def _maintainer_internal_id() -> Optional[int]:
    """The configured module maintainer's internal id, or None when unset."""
    from storage.service.user import get_module_maintainer_user_id

    return get_module_maintainer_user_id()


def _s3_bucket() -> str:
    """The shared bundle bucket, or raise when this process has no S3 configured."""
    bucket = os.environ.get("Y_AGENT_S3_BUCKET", "").strip()
    if not bucket:
        raise DshBundleUnavailable("Y_AGENT_S3_BUCKET is not configured")
    return bucket


def _read_bundle_bytes(storage_key: str) -> bytes:
    import boto3

    obj = boto3.client("s3").get_object(Bucket=_s3_bucket(), Key=storage_key)
    body = obj["Body"].read(MAX_BUNDLE_BYTES + 1)
    if len(body) > MAX_BUNDLE_BYTES:
        raise DshBundleUnavailable("module bundle exceeds the size limit")
    return body


def _caller_admitted(user_id: int) -> bool:
    """Whether the caller is an admitted account, like the API auth gate.

    `authenticated` scope means any signed-in admitted user; the worker only
    sees a chat owner's internal id, so this re-checks admission with the same
    service the middleware uses. A miss refuses the bundle.
    """
    from storage.service.user_access import request_admitted

    return bool(request_admitted(user_id, None).get("admitted"))


def _resolve_active_version(user_id: int, slug: str):
    """The owner's active module version row, or raise when unusable."""
    from storage.repository import module as module_repo

    module, version = module_repo.get_active_version_by_slug(user_id, slug)
    if module is None:
        raise DshBundleUnavailable(f"module {slug!r} is not installed for this owner")
    if not module.enabled:
        raise DshBundleUnavailable(f"module {slug!r} is disabled")
    if version is None:
        raise DshBundleUnavailable(f"module {slug!r} has no active version")
    if not version.api_sha256 or not version.api_storage_key:
        raise DshBundleUnavailable(f"module {slug!r} v{version.version_no} has no API bundle")
    return version


def _version_for_caller(maintainer: int, user_id: int, slug: str):
    """The version whose overrides this caller may render, or raise.

    The maintainer reads their own active row. Any other owner reads the
    maintainer's row only when that active version declared
    `dispatch_scope: authenticated`; the module HTTP dispatcher works the same
    way, resolving one owner's version and widening only the caller.
    """
    if maintainer == user_id:
        return _resolve_active_version(user_id, slug)
    if not _caller_admitted(user_id):
        raise DshBundleUnavailable("dsh overrides: caller is not admitted")
    version = _resolve_active_version(maintainer, slug)
    if version.dispatch_scope != "authenticated":
        raise DshBundleUnavailable(
            f"module {slug!r} v{version.version_no} is not published to authenticated users"
        )
    return version


def _extract_overrides(api_bytes: bytes, expected_sha256: str) -> Dict[str, Any]:
    """Lift `overrides/*` out of one verified bundle into a transport manifest.

    Returns the document `dsh_overrides.bundle_from_json` consumes: `launch`
    (the template text) and `plugins`/`sources` (the manifest rows and each
    plugin's source text). The zip's code members are ignored entirely.
    """
    actual = hashlib.sha256(api_bytes).hexdigest()
    if actual != (expected_sha256 or "").strip().lower():
        raise DshBundleUnavailable("module bundle hash mismatch")

    try:
        archive = zipfile.ZipFile(io.BytesIO(api_bytes))
    except zipfile.BadZipFile as exc:
        raise DshBundleUnavailable("module bundle is not a zip archive") from exc

    total = 0
    members: Dict[str, bytes] = {}
    with archive:
        for info in archive.infolist():
            name = info.filename
            if info.is_dir():
                continue
            # Only the overrides resources are read; a traversal or absolute
            # name is refused rather than normalized away.
            if not name.startswith(OVERRIDES_PREFIX) or ".." in name.split("/"):
                continue
            total += info.file_size
            if total > MAX_UNCOMPRESSED_BYTES:
                raise DshBundleUnavailable("module overrides exceed the size limit")
            members[name] = archive.read(info)

    if MANIFEST_MEMBER not in members or LAUNCH_MEMBER not in members:
        raise DshBundleUnavailable("module bundle has no overrides manifest")
    try:
        manifest = json.loads(members[MANIFEST_MEMBER].decode("utf-8"))
        launch = members[LAUNCH_MEMBER].decode("utf-8")
    except (UnicodeDecodeError, ValueError) as exc:
        raise DshBundleUnavailable("module overrides are not readable text") from exc
    if not isinstance(manifest, dict):
        raise DshBundleUnavailable("module overrides manifest is not an object")

    # The transport carries the launch text itself, plus each declared plugin's
    # source, keyed by the manifest's own `file` name.
    sources: Dict[str, str] = {}
    for entry in manifest.get("plugins") or []:
        name = entry.get("file") if isinstance(entry, dict) else None
        if not isinstance(name, str) or "/" in name:
            continue
        raw = members.get(OVERRIDES_PREFIX + "plugins/" + name)
        if raw is not None:
            sources[name] = raw.decode("utf-8", "replace")

    document = dict(manifest)
    document["launch"] = launch
    document["sources"] = sources
    document.pop("launch_yaml", None)
    return document


def load_module_overrides(user_id: int, slug: str = "agent") -> Optional[Dict[str, Any]]:
    """The overrides manifest this owner's launch may render, or None.

    The maintainer gets their own active version. Any other owner gets the
    maintainer's active version only when it declared
    `dispatch_scope: authenticated` and the caller is admitted (todo 4638),
    matching the module HTTP dispatcher's per-version scope; a version left at
    the `maintainer` default stays private. Read straight from the immutable
    bundle in S3 so a worker process without the `api` package can reach it.
    Never raises.
    """
    try:
        maintainer = _maintainer_internal_id()
        if maintainer is None:
            logger.debug("dsh overrides: module maintainer is not configured")
            return None
        version = _version_for_caller(maintainer, user_id, slug)
        api_bytes = _read_bundle_bytes(version.api_storage_key)
        document = _extract_overrides(api_bytes, version.api_sha256)
        logger.info(
            "dsh overrides: read module {!r} v{} from the bundle store owner={} scope={}",
            slug, version.version_no, user_id, version.dispatch_scope,
        )
        return document
    except Exception as exc:
        # No module runtime, no bucket, no module row, an outage, a corrupt
        # archive: the launch must not depend on any of them.
        logger.debug("dsh overrides: module bundle unavailable: {}", exc)
        return None
