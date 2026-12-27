"""Push a fixed control-plane revision to execution nodes and roll back (todo 5124 S5).

The control-plane checkout (or a caller-provided source directory) is the
revision authority: its ``REVISION`` file is the only source SHA, and the
archive built from its source paths is pushed over SSH. Nodes keep a backup of
the previous source tree under ``<repo>/.node-revisions`` and record the
previous revision in ``REVISION_PREVIOUS`` for rollback. No EC2 write or wake
path is used here.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import tarfile
import time
from pathlib import Path
from typing import Optional

from agent.node_state import DatabaseMarkers
from agent.node_transport import SOURCE_PATHS, NodeTransportError, SSHNodeTransport
from storage.repository import user as user_repo
from storage.service import vm_config as vm_service

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
BACKUP_DIRNAME = ".node-revisions"
TARGET_MARKER_ACTION = "node_upgrade"
TARGET_MARKER_NAME = "target_revision"
HEALTH_WAIT_SECONDS = 15
HEALTH_POLL_SECONDS = 0.5


def validate_sha(value: str) -> str:
    if not isinstance(value, str) or not SHA_RE.match(value):
        raise ValueError(f"invalid revision SHA: {value!r}")
    return value


def _safe_backup_name(revision: str) -> str:
    if revision and SHA_RE.match(revision):
        return revision
    if not revision:
        return "none"
    digest = hashlib.sha256(revision.encode("utf-8")).hexdigest()[:16]
    return f"legacy-{digest}"


def node_repo_path(work_dir: str) -> str:
    """Resolve the node checkout path (``<work_dir>/code/y-agent``)."""
    if not work_dir or not isinstance(work_dir, str):
        raise ValueError("node has no work_dir configured")
    cleaned = work_dir.rstrip("/")
    if cleaned.endswith("/code/y-agent"):
        return cleaned
    return f"{cleaned}/code/y-agent"


def source_revision(source_dir: str) -> str:
    path = Path(source_dir) / "REVISION"
    if not path.is_file():
        raise ValueError(f"source directory has no REVISION file: {source_dir}")
    return validate_sha(path.read_text(encoding="utf-8").strip())


def _tar_filter(info: tarfile.TarInfo):
    parts = set(info.name.split("/"))
    if parts.intersection({"__pycache__", ".venv", ".git", ".cache", ".env"}):
        return None
    if info.name.endswith(".pyc") or info.name.endswith("REVISION"):
        return None
    return info


def build_source_archive(source_dir: str, source_paths=SOURCE_PATHS) -> tuple[bytes, list[str]]:
    root = Path(source_dir)
    included = [name for name in source_paths if (root / name).exists()]
    if not included:
        raise ValueError(f"source directory has none of the source paths: {source_dir}")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name in included:
            archive.add(str(root / name), arcname=name, recursive=True, filter=_tar_filter)
    return buffer.getvalue(), included


def resolve_targets(user_specs=(), *, all_default: bool = False, markers=None):
    """Resolve explicit user specs (internal id or email) to default EC2 nodes."""
    targets = []
    skipped = []
    if all_default:
        for user_id in sorted(vm_service.list_user_ids_with_config("default")):
            node = vm_service.get_config(user_id, "default")
            if node is None:
                continue
            if not node.ec2_instance_id or not node.ec2_region:
                skipped.append({"user_id": user_id, "name": node.name, "reason": "no_ec2"})
                continue
            targets.append((user_id, node))
        return targets, skipped
    for spec in user_specs:
        text = str(spec).strip()
        if not text:
            continue
        user_id: Optional[int]
        if text.isdigit():
            user_id = int(text)
        else:
            record = user_repo.get_user_by_normalized_email(text)
            user_id = int(record.id) if record is not None else None
        if user_id is None:
            raise ValueError(f"unknown user: {spec}")
        node = vm_service.get_config(user_id, "default")
        if node is None:
            raise ValueError(f"user {user_id} has no default node")
        if not node.ec2_instance_id or not node.ec2_region:
            raise ValueError(f"user {user_id} default node has no EC2 instance")
        targets.append((user_id, node))
    if not targets:
        raise ValueError("no target node selected; pass --user or --all")
    return targets, skipped


def target_marker_action(user_id: int, node_name: str) -> str:
    return f"{TARGET_MARKER_ACTION}:{user_id}:{node_name}"


def get_target_revision(user_id: int, node_name: str = "default", markers=None) -> Optional[str]:
    store = markers or DatabaseMarkers()
    raw = store.get_text(target_marker_action(user_id, node_name), TARGET_MARKER_NAME)
    return raw.strip() if raw and raw.strip() else None


def set_target_revision(user_id: int, node_name: str, revision: str, markers=None) -> None:
    store = markers or DatabaseMarkers()
    store.set_text(target_marker_action(user_id, node_name), TARGET_MARKER_NAME, revision.strip())


def clear_target_revision(user_id: int, node_name: str = "default", markers=None) -> None:
    store = markers or DatabaseMarkers()
    store.delete(target_marker_action(user_id, node_name), TARGET_MARKER_NAME)


def _read_revision(transport, repo: str) -> Optional[str]:
    value = transport.read_file(f"{repo}/REVISION")
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _read_optional(transport, path: str) -> Optional[str]:
    value = transport.read_file(path)
    if value is None:
        return None
    stripped = value.strip()
    return stripped if stripped else None


def _write_optional(transport, path: str, value: Optional[str]) -> None:
    if value is None:
        transport.remove_file(path)
    else:
        transport.write_file_atomic(path, value + "\n")


def _lock_hashes(transport, repo: str) -> tuple[str, str]:
    digests = []
    for name in ("pyproject.toml", "uv.lock"):
        content = transport.read_file(f"{repo}/{name}") or ""
        digests.append(hashlib.sha256(content.encode("utf-8")).hexdigest())
    return tuple(digests)


def _wait_healthy(transport, repo: str, expected_revision: Optional[str]) -> dict:
    deadline = time.monotonic() + HEALTH_WAIT_SECONDS
    service = "unknown"
    http = "000"
    revision = None
    while True:
        service = transport.service_status()
        http = transport.health_http_code()
        revision = _read_revision(transport, repo)
        revision_ok = expected_revision is None or revision == expected_revision
        if service == "active" and http == "200" and revision_ok:
            return {"service": service, "http": http, "revision": revision}
        if time.monotonic() >= deadline:
            break
        time.sleep(HEALTH_POLL_SECONDS)
    raise NodeTransportError(
        "node health verification failed: "
        f"service={service} http={http} revision={revision!r} expected={expected_revision!r}"
    )


def _close(transport) -> None:
    close = getattr(transport, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


def _record_audit(user_id, node_name, action, result, *, repo, revision=None, detail=None) -> None:
    """Best-effort append-only lifecycle audit when S6's audit service exists."""
    try:
        from storage.service import node_lifecycle_audit as audit_service
    except Exception:
        return
    actor = f"maintainer:{os.environ.get('SUDO_USER') or os.environ.get('USER', 'unknown')}"
    resource_ids = {}
    if revision:
        resource_ids["revision"] = revision
    if repo:
        resource_ids["repo"] = repo
    try:
        audit_service.record_event(
            actor=actor,
            user_id=user_id,
            node=node_name,
            action=action,
            result=result,
            resource_ids=resource_ids,
            detail=detail,
        )
    except Exception:
        return


def _sync_git(transport, repo: str, revision: Optional[str]) -> str:
    if not revision:
        return "skipped"
    sync = getattr(transport, "sync_git_checkout", None)
    if not callable(sync):
        return "unsupported"
    try:
        return sync(repo, revision)
    except Exception:
        return "failed"


def upgrade_nodes(
    *,
    source_dir: str,
    target_sha: Optional[str] = None,
    targets=None,
    user_specs=(),
    all_default: bool = False,
    dry_run: bool = False,
    transport_factory=SSHNodeTransport,
    markers=None,
) -> dict:
    resolved = source_revision(source_dir)
    target = validate_sha(target_sha) if target_sha else resolved
    if target != resolved:
        raise ValueError(
            f"target SHA {target} does not match source {source_dir} REVISION {resolved}"
        )
    if targets is None:
        targets, skipped = resolve_targets(user_specs, all_default=all_default, markers=markers)
    else:
        skipped = []
    results = []
    archive = None
    included = []
    if not dry_run and targets:
        archive, included = build_source_archive(source_dir)
    for user_id, node in targets:
        try:
            repo = node_repo_path(node.work_dir)
        except ValueError as exc:
            results.append(
                {"ok": False, "user_id": user_id, "node": node.name, "error": str(exc)}
            )
            continue
        if dry_run:
            results.append(
                {
                    "ok": True,
                    "dry_run": True,
                    "status": "would_upgrade",
                    "user_id": user_id,
                    "node": node.name,
                    "ec2_instance_id": node.ec2_instance_id,
                    "repo": repo,
                    "target_sha": target,
                }
            )
            continue
        results.append(
            _upgrade_one(
                user_id,
                node,
                repo=repo,
                archive=archive,
                included_paths=included,
                target_sha=target,
                transport_factory=transport_factory,
                markers=markers,
            )
        )
    return {
        "action": "upgrade",
        "target_sha": target,
        "source_dir": source_dir,
        "dry_run": dry_run,
        "results": results,
        "skipped": skipped,
        "ok": all(item.get("ok") for item in results),
    }


def _upgrade_one(
    user_id,
    node,
    *,
    repo,
    archive,
    included_paths,
    target_sha,
    transport_factory,
    markers,
) -> dict:
    base = {
        "user_id": user_id,
        "node": node.name,
        "ec2_instance_id": node.ec2_instance_id,
        "repo": repo,
        "target_sha": target_sha,
    }
    transport = None
    try:
        transport = transport_factory(node)
        old_revision = _read_revision(transport, repo) or transport.git_head(repo) or ""
        old_prev = _read_optional(transport, f"{repo}/REVISION_PREVIOUS")
        old_prev_backup = _read_optional(transport, f"{repo}/REVISION_PREVIOUS_BACKUP")
        backup_name = _safe_backup_name(old_revision)
        backup_path = f"{repo}/{BACKUP_DIRNAME}/{backup_name}.tar.gz"
        transport.backup_tree(repo, SOURCE_PATHS, backup_path)
    except Exception as exc:
        _close(transport)
        return {**base, "ok": False, "stage": "prepare", "error": str(exc)[:300], "rolled_back": None}

    mutated = False
    uv_ran = False
    lock_changed = False
    try:
        _write_optional(transport, f"{repo}/REVISION_PREVIOUS", old_revision or None)
        _write_optional(transport, f"{repo}/REVISION_PREVIOUS_BACKUP", backup_name)
        old_hashes = _lock_hashes(transport, repo)
        transport.sync_tree(archive, repo, included_paths)
        mutated = True
        git_state = _sync_git(transport, repo, target_sha)
        transport.write_file_atomic(f"{repo}/REVISION", target_sha + "\n")
        new_hashes = _lock_hashes(transport, repo)
        lock_changed = old_hashes != new_hashes
        if lock_changed or not transport.has_venv(repo):
            transport.uv_sync(repo)
            uv_ran = True
        transport.restart_file_service()
        health = _wait_healthy(transport, repo, target_sha)
        set_target_revision(user_id, node.name, target_sha, markers)
        _record_audit(
            user_id,
            node.name,
            "upgrade",
            "succeeded",
            repo=repo,
            revision=target_sha,
            detail=f"old={old_revision or 'none'} new={target_sha}",
        )
        return {
            **base,
            "ok": True,
            "old_revision": old_revision or None,
            "revision": target_sha,
            "backup": backup_name,
            "uv_sync": uv_ran,
            "git_checkout": git_state,
            "health": health,
        }
    except Exception as exc:
        error = str(exc)[:300]
        rollback_error = None
        rolled_back = False
        if mutated:
            try:
                transport.restore_tree(backup_path, repo, SOURCE_PATHS)
                _sync_git(transport, repo, old_revision or None)
                if old_revision:
                    transport.write_file_atomic(f"{repo}/REVISION", old_revision + "\n")
                else:
                    transport.remove_file(f"{repo}/REVISION")
                _write_optional(transport, f"{repo}/REVISION_PREVIOUS", old_prev)
                _write_optional(transport, f"{repo}/REVISION_PREVIOUS_BACKUP", old_prev_backup)
                if uv_ran or lock_changed:
                    transport.uv_sync(repo)
                transport.restart_file_service()
                _wait_healthy(transport, repo, old_revision or None)
                if old_revision:
                    set_target_revision(user_id, node.name, old_revision, markers)
                else:
                    clear_target_revision(user_id, node.name, markers)
                rolled_back = True
            except Exception as rb_exc:
                rollback_error = str(rb_exc)[:300]
        else:
            rolled_back = True
        _record_audit(
            user_id,
            node.name,
            "upgrade",
            "failed",
            repo=repo,
            revision=target_sha,
            detail=f"old={old_revision or 'none'} new={target_sha} rolled_back={rolled_back} error={error}",
        )
        return {
            **base,
            "ok": False,
            "error": error,
            "rolled_back": rolled_back,
            "rollback_error": rollback_error,
            "old_revision": old_revision or None,
        }
    finally:
        _close(transport)


def rollback_nodes(
    *,
    targets=None,
    user_specs=(),
    all_default: bool = False,
    dry_run: bool = False,
    transport_factory=SSHNodeTransport,
    markers=None,
) -> dict:
    if targets is None:
        targets, skipped = resolve_targets(user_specs, all_default=all_default, markers=markers)
    else:
        skipped = []
    results = []
    for user_id, node in targets:
        try:
            repo = node_repo_path(node.work_dir)
        except ValueError as exc:
            results.append(
                {"ok": False, "user_id": user_id, "node": node.name, "error": str(exc)}
            )
            continue
        if dry_run:
            results.append(
                {
                    "ok": True,
                    "dry_run": True,
                    "status": "would_rollback",
                    "user_id": user_id,
                    "node": node.name,
                    "ec2_instance_id": node.ec2_instance_id,
                    "repo": repo,
                }
            )
            continue
        results.append(
            _rollback_one(
                user_id,
                node,
                repo=repo,
                transport_factory=transport_factory,
                markers=markers,
            )
        )
    return {
        "action": "rollback",
        "dry_run": dry_run,
        "results": results,
        "skipped": skipped,
        "ok": all(item.get("ok") for item in results),
    }


def _rollback_one(user_id, node, *, repo, transport_factory, markers) -> dict:
    base = {"user_id": user_id, "node": node.name, "repo": repo}
    transport = None
    try:
        transport = transport_factory(node)
        current_revision = _read_revision(transport, repo) or transport.git_head(repo) or ""
        previous_revision = _read_optional(transport, f"{repo}/REVISION_PREVIOUS")
        if not previous_revision:
            return {**base, "ok": False, "error": "no previous revision recorded"}
        previous_backup_name = _read_optional(transport, f"{repo}/REVISION_PREVIOUS_BACKUP")
        if not previous_backup_name:
            previous_backup_name = _safe_backup_name(previous_revision)
        previous_backup_path = f"{repo}/{BACKUP_DIRNAME}/{previous_backup_name}.tar.gz"
        if not transport.file_exists(previous_backup_path):
            return {**base, "ok": False, "error": "rollback backup not found"}
        old_prev = previous_revision
        old_prev_backup = previous_backup_name
        current_backup_name = _safe_backup_name(current_revision or "current")
        current_backup_path = f"{repo}/{BACKUP_DIRNAME}/{current_backup_name}.tar.gz"
        transport.backup_tree(repo, SOURCE_PATHS, current_backup_path)
    except Exception as exc:
        _close(transport)
        return {**base, "ok": False, "stage": "prepare", "error": str(exc)[:300]}

    mutated = False
    uv_ran = False
    try:
        old_hashes = _lock_hashes(transport, repo)
        transport.restore_tree(previous_backup_path, repo, SOURCE_PATHS)
        mutated = True
        git_state = _sync_git(transport, repo, previous_revision)
        transport.write_file_atomic(f"{repo}/REVISION", previous_revision + "\n")
        _write_optional(transport, f"{repo}/REVISION_PREVIOUS", current_revision or None)
        _write_optional(transport, f"{repo}/REVISION_PREVIOUS_BACKUP", current_backup_name)
        new_hashes = _lock_hashes(transport, repo)
        if old_hashes != new_hashes or not transport.has_venv(repo):
            transport.uv_sync(repo)
            uv_ran = True
        transport.restart_file_service()
        health = _wait_healthy(transport, repo, previous_revision)
        set_target_revision(user_id, node.name, previous_revision, markers)
        _record_audit(
            user_id,
            node.name,
            "rollback",
            "succeeded",
            repo=repo,
            revision=previous_revision,
            detail=f"from={current_revision or 'none'} to={previous_revision}",
        )
        return {
            **base,
            "ok": True,
            "from_revision": current_revision or None,
            "revision": previous_revision,
            "git_checkout": git_state,
            "health": health,
        }
    except Exception as exc:
        error = str(exc)[:300]
        rollback_error = None
        restored_current = False
        if mutated:
            try:
                transport.restore_tree(current_backup_path, repo, SOURCE_PATHS)
                _sync_git(transport, repo, current_revision or None)
                if current_revision:
                    transport.write_file_atomic(f"{repo}/REVISION", current_revision + "\n")
                else:
                    transport.remove_file(f"{repo}/REVISION")
                _write_optional(transport, f"{repo}/REVISION_PREVIOUS", old_prev)
                _write_optional(transport, f"{repo}/REVISION_PREVIOUS_BACKUP", old_prev_backup)
                if uv_ran:
                    transport.uv_sync(repo)
                transport.restart_file_service()
                _wait_healthy(transport, repo, current_revision or None)
                restored_current = True
            except Exception as restore_exc:
                rollback_error = str(restore_exc)[:300]
        _record_audit(
            user_id,
            node.name,
            "rollback",
            "failed",
            repo=repo,
            revision=previous_revision,
            detail=f"from={current_revision or 'none'} to={previous_revision} restored_current={restored_current} error={error}",
        )
        return {
            **base,
            "ok": False,
            "error": error,
            "restored_current": restored_current,
            "restore_error": rollback_error,
        }
    finally:
        _close(transport)
