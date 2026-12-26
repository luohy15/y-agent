"""T5: EC2 mv/mount/bind/rollback tooling and configuration rendering for todo 5069.

Every mutating command requires ``--apply``; the default is a dry-run plan.
Tests exercise the real mv/bind/mount/rollback flow inside an unprivileged mount
namespace with tmpfs standing in for S3 Files; production EC2 changes are left
to the separately authorized T6 window.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

from .common import load_json, now_iso, write_json
from .inventory import scan_local_tree
from .rules import classify_path, is_bindable_category, normalize_rel

EC2_TEMPLATE_DIR = Path(__file__).resolve().parent / "ec2"
SERVICE_MARKER = "# y-agent 5069"
DEFAULT_SERVICE_NAME = "s3files-bind.service"
DEFAULT_FSTAB = "/etc/fstab"
DEFAULT_SYSTEMD_DIR = "/etc/systemd/system"
DEFAULT_CONFIG_DIR = "/etc/y-agent"
DEFAULT_SYSTEMCTL = "systemctl"
DEFAULT_REPO_ROOT = str(Path(__file__).resolve().parents[2])


class CutoverError(RuntimeError):
    pass


def load_config(path: str | Path) -> dict[str, Any]:
    raw = load_json(Path(path))
    cfg: dict[str, Any] = {
        "workspace": raw.get("workspace"),
        "ebs_copy": raw.get("ebs_copy"),
        "mount_type": raw.get("mount_type"),
        "mount_source": raw.get("mount_source"),
        "mount_options": raw.get("mount_options", ""),
        "bind_manifest": raw.get("bind_manifest"),
        "fstab_path": raw.get("fstab_path", DEFAULT_FSTAB),
        "systemd_dir": raw.get("systemd_dir", DEFAULT_SYSTEMD_DIR),
        "config_dir": raw.get("config_dir", DEFAULT_CONFIG_DIR),
        "systemctl": raw.get("systemctl", DEFAULT_SYSTEMCTL),
        "python": raw.get("python", sys.executable),
        "repo_root": raw.get("repo_root", DEFAULT_REPO_ROOT),
        "service_name": raw.get("service_name", DEFAULT_SERVICE_NAME),
    }
    for key in ("workspace", "ebs_copy", "mount_type", "mount_source", "bind_manifest"):
        if not cfg.get(key):
            raise CutoverError(f"config missing required key: {key}")
    if not str(cfg["workspace"]).startswith("/") or not str(cfg["ebs_copy"]).startswith("/"):
        raise CutoverError("workspace and ebs_copy must be absolute paths")
    if Path(str(cfg["workspace"])) == Path(str(cfg["ebs_copy"])):
        raise CutoverError("workspace and ebs_copy must differ")
    if cfg["mount_type"] == "s3files":
        options = str(cfg["mount_options"])
        if "_netdev" not in [part.strip() for part in options.split(",")]:
            raise CutoverError("s3files mount_options must include _netdev")
        if "nofail" in [part.strip() for part in options.split(",")]:
            raise CutoverError("s3files mount_options must not include nofail")
    return cfg


def validate_bind_manifest(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    entries = manifest.get("entries")
    if not isinstance(entries, list):
        raise CutoverError("bind manifest has no entries list")
    seen: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for raw in entries:
        rel = normalize_rel(str(raw.get("path") or ""))
        if not rel:
            raise CutoverError("bind manifest entry has empty path")
        kind = raw.get("type")
        if kind not in ("dir", "file"):
            raise CutoverError(f"unsupported bind entry type {kind!r} for {rel}")
        category = classify_path(rel, is_dir=(kind == "dir"))
        if category == "reserved" or not is_bindable_category(category):
            raise CutoverError(
                f"bind manifest entry {rel} has non-bindable category {category}"
            )
        if rel in seen:
            raise CutoverError(f"duplicate bind entry: {rel}")
        seen.add(rel)
        normalized.append({**raw, "path": rel, "category": category})
    sorted_paths = sorted(item["path"] for item in normalized)
    for previous, current in zip(sorted_paths, sorted_paths[1:], strict=False):
        if current.startswith(previous + "/"):
            raise CutoverError(
                f"overlapping bind entries: {previous} and {current}"
            )
    return sorted(normalized, key=lambda item: item["path"])


def load_bind_manifest(path: str | Path) -> dict[str, Any]:
    manifest = load_json(Path(path))
    manifest["entries"] = validate_bind_manifest(manifest)
    return manifest


def findmnt_mountpoint(target: str | Path) -> dict[str, Any] | None:
    try:
        result = subprocess.run(
            [
                "findmnt",
                "-n",
                "-o",
                "TARGET,SOURCE,FSTYPE",
                "--mountpoint",
                str(target),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if result.returncode != 0 or not result.stdout.strip():
        return None
    line = result.stdout.strip().splitlines()[0]
    parts = line.split(None, 2)
    if len(parts) < 3:
        return None
    return {"target": parts[0], "source": parts[1], "fstype": parts[2]}


def source_matches(source_field: str, expected_source: str) -> bool:
    if source_field == expected_source:
        return True
    match = re.search(r"\[(.*)\]$", source_field)
    if match:
        return os.path.realpath(match.group(1)) == os.path.realpath(expected_source)
    return False


def run_command(cmd: list[str], *, apply: bool, actions: list[str]) -> int:
    rendered = " ".join(cmd)
    actions.append(rendered)
    if not apply:
        return 0
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except OSError as exc:
        raise CutoverError(f"command could not start: {rendered}: {exc}") from exc
    if result.returncode != 0:
        raise CutoverError(
            f"command failed ({result.returncode}): {rendered}: "
            f"{(result.stdout + result.stderr).strip()}"
        )
    return result.returncode


def _entry_paths(cfg: dict[str, Any], entry: dict[str, Any]) -> tuple[Path, Path]:
    source = Path(str(cfg["ebs_copy"])) / entry["path"]
    target = Path(str(cfg["workspace"])) / entry["path"]
    return source, target


def apply_binds(
    cfg: dict[str, Any],
    manifest: dict[str, Any],
    *,
    apply: bool,
) -> dict[str, Any]:
    actions: list[str] = []
    results: list[dict[str, Any]] = []
    errors: list[str] = []
    for entry in manifest["entries"]:
        source, target = _entry_paths(cfg, entry)
        rel = entry["path"]
        info = findmnt_mountpoint(target)
        if info and source_matches(info["source"], str(source)):
            results.append({"path": rel, "status": "already_bound", "source": str(source)})
            continue
        if info and apply:
            errors.append(
                f"{rel}: target already a mountpoint from {info['source']}"
            )
            results.append({"path": rel, "status": "error", "reason": "already_mounted"})
            continue
        if apply:
            if not source.exists():
                errors.append(f"{rel}: EBS source missing: {source}")
                results.append({"path": rel, "status": "error", "reason": "source_missing"})
                continue
            if entry["type"] == "dir":
                if target.exists() and not target.is_dir():
                    errors.append(f"{rel}: target exists but is not a directory")
                    results.append(
                        {"path": rel, "status": "error", "reason": "target_type_conflict"}
                    )
                    continue
                if not target.exists():
                    target.mkdir(parents=True, exist_ok=True)
            else:
                if target.exists() and target.is_dir():
                    errors.append(f"{rel}: target exists but is a directory")
                    results.append(
                        {"path": rel, "status": "error", "reason": "target_type_conflict"}
                    )
                    continue
                if not target.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.touch()
        try:
            run_command(["mount", "--bind", str(source), str(target)], apply=apply, actions=actions)
        except CutoverError as exc:
            errors.append(f"{rel}: {exc}")
            results.append({"path": rel, "status": "error", "reason": str(exc)})
            continue
        results.append(
            {
                "path": rel,
                "type": entry["type"],
                "status": "bound" if apply else "planned_bind",
                "source": str(source),
                "target": str(target),
            }
        )
    return {
        "apply": apply,
        "dry_run": not apply,
        "actions": actions,
        "results": results,
        "errors": errors,
    }


def unmount_binds(
    cfg: dict[str, Any],
    manifest: dict[str, Any],
    *,
    apply: bool,
) -> dict[str, Any]:
    actions: list[str] = []
    results: list[dict[str, Any]] = []
    errors: list[str] = []
    for entry in reversed(manifest["entries"]):
        source, target = _entry_paths(cfg, entry)
        rel = entry["path"]
        info = findmnt_mountpoint(target)
        if info is None:
            results.append({"path": rel, "status": "not_mounted"})
            continue
        if not source_matches(info["source"], str(source)):
            errors.append(
                f"{rel}: mounted from unexpected source {info['source']} (expected {source})"
            )
            results.append(
                {"path": rel, "status": "error", "reason": "source_mismatch"}
            )
            continue
        try:
            run_command(["umount", str(target)], apply=apply, actions=actions)
        except CutoverError as exc:
            errors.append(f"{rel}: {exc}")
            results.append({"path": rel, "status": "error", "reason": str(exc)})
            continue
        results.append(
            {
                "path": rel,
                "status": "unmounted" if apply else "planned_unmount",
            }
        )
    return {
        "apply": apply,
        "dry_run": not apply,
        "actions": actions,
        "results": results,
        "errors": errors,
    }


def workspace_mount_matches(cfg: dict[str, Any], mount_info: dict[str, Any] | None) -> bool:
    if mount_info is None:
        return False
    if mount_info["fstype"] != cfg["mount_type"]:
        return False
    return source_matches(mount_info["source"], str(cfg["mount_source"]))


def verify_state(cfg: dict[str, Any], manifest: dict[str, Any]) -> dict[str, Any]:
    workspace = Path(str(cfg["workspace"]))
    issues: list[str] = []
    mount_info = findmnt_mountpoint(workspace)
    if mount_info is None:
        issues.append(f"workspace not mounted: {workspace}")
    else:
        if mount_info["fstype"] != cfg["mount_type"]:
            issues.append(
                f"workspace mount fstype {mount_info['fstype']} != {cfg['mount_type']}"
            )
        if not source_matches(mount_info["source"], str(cfg["mount_source"])):
            issues.append(
                f"workspace mount source {mount_info['source']} != {cfg['mount_source']}"
            )
    bind_results: list[dict[str, Any]] = []
    bound = 0
    for entry in manifest["entries"]:
        source, target = _entry_paths(cfg, entry)
        info = findmnt_mountpoint(target)
        ok = info is not None and source_matches(info["source"], str(source))
        if ok:
            bound += 1
        else:
            issues.append(f"bind not active or wrong source: {entry['path']}")
        bind_results.append(
            {
                "path": entry["path"],
                "ok": ok,
                "mounted": info is not None,
                "source": info["source"] if info else None,
            }
        )
    lost_found = []
    if workspace.is_dir():
        try:
            for child in sorted(workspace.iterdir(), key=lambda item: item.name):
                if child.name.startswith(".s3files-lost+found"):
                    lost_found.append(child.name)
        except OSError:
            pass
    return {
        "ok": not issues,
        "workspace": str(workspace),
        "mount": mount_info,
        "bind_total": len(manifest["entries"]),
        "bind_active": bound,
        "binds": bind_results,
        "lost_found": lost_found,
        "issues": issues,
    }


def _package_version(package: str) -> str | None:
    commands = (
        ["rpm", "-q", "--qf", "%{VERSION}", package],
        ["dpkg-query", "-W", "-f=${Version}", package],
    )
    for cmd in commands:
        if shutil.which(cmd[0]) is None:
            continue
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip().splitlines()[0]
    return None


def _version_at_least(version: str, minimum: tuple[int, int, int]) -> bool:
    parts = re.findall(r"\d+", version)
    if not parts:
        return False
    numbers = tuple(int(part) for part in parts[:3])
    numbers = numbers + (0,) * (3 - len(numbers))
    return numbers >= minimum


def preflight_state(cfg: dict[str, Any], manifest: dict[str, Any]) -> dict[str, Any]:
    issues: list[str] = []
    checks: dict[str, Any] = {}
    for tool in ("findmnt", "mount", "umount"):
        found = shutil.which(tool)
        checks[tool] = found
        if found is None:
            issues.append(f"missing host command: {tool}")
    if cfg["mount_type"] == "s3files":
        version = _package_version("amazon-efs-utils")
        checks["amazon-efs-utils_version"] = version
        if version is None:
            issues.append("amazon-efs-utils is not installed")
        elif not _version_at_least(version, (3, 0, 0)):
            issues.append(f"amazon-efs-utils {version} is older than 3.0.0")
        helper = next(
            (
                candidate
                for candidate in (
                    shutil.which("mount.s3files"),
                    "/sbin/mount.s3files",
                    "/usr/sbin/mount.s3files",
                )
                if candidate and Path(candidate).exists()
            ),
            None,
        )
        checks["mount_s3files_helper"] = helper
        if helper is None:
            issues.append("mount.s3files helper not found (verify amazon-efs-utils)")
    workspace = Path(str(cfg["workspace"]))
    ebs_copy = Path(str(cfg["ebs_copy"]))
    checks["workspace_exists"] = workspace.is_dir()
    checks["workspace_is_mountpoint"] = findmnt_mountpoint(workspace) is not None
    checks["ebs_copy_exists"] = ebs_copy.exists()
    if not workspace.is_dir() or workspace.is_symlink():
        issues.append(f"workspace missing or not a plain dir: {workspace}")
    if checks["workspace_is_mountpoint"]:
        issues.append(f"workspace already mounted: {workspace}")
    if ebs_copy.exists():
        issues.append(f"EBS copy path already exists (or already switched): {ebs_copy}")
    checks["same_parent"] = workspace.parent.resolve() == ebs_copy.parent.resolve()
    if not checks["same_parent"]:
        issues.append("workspace and ebs_copy are not siblings (rename may cross filesystems)")
    if workspace.exists():
        checks["workspace_dev"] = os.stat(workspace).st_dev
        checks["workspace_parent_dev"] = os.stat(workspace.parent).st_dev
        if checks["workspace_dev"] != checks["workspace_parent_dev"]:
            issues.append("workspace is not on the same filesystem as its parent")
    for entry in manifest["entries"]:
        if not (workspace / entry["path"]).exists():
            issues.append(f"bind source missing in current workspace: {entry['path']}")
    return {
        "generated_at": now_iso(),
        "tool": "scripts.storage_mount.ec2_cutover preflight",
        "ok": not issues,
        "checks": checks,
        "issues": issues,
        "bind_entries": len(manifest["entries"]),
    }


def _recover_failed_switch(
    cfg: dict[str, Any],
    manifest: dict[str, Any],
    *,
    apply: bool,
) -> dict[str, Any]:
    """Best-effort restore after mv/mount/verify failure inside switch --apply."""
    workspace = Path(str(cfg["workspace"]))
    ebs_copy = Path(str(cfg["ebs_copy"]))
    recovery_actions: list[str] = []
    recovery_errors: list[str] = []
    if not apply:
        return {
            "attempted": False,
            "status": "not_applicable",
            "actions": recovery_actions,
            "errors": recovery_errors,
        }
    if not ebs_copy.exists():
        return {
            "attempted": False,
            "status": "not_needed",
            "actions": recovery_actions,
            "errors": recovery_errors,
            "restored_workspace": str(workspace),
            "ebs_copy_exists": False,
        }
    bind_report = unmount_binds(cfg, manifest, apply=True)
    recovery_actions.extend(bind_report["actions"])
    recovery_errors.extend(bind_report["errors"])
    mount_info = findmnt_mountpoint(workspace)
    if mount_info is not None:
        try:
            run_command(
                ["umount", str(workspace)], apply=True, actions=recovery_actions
            )
        except CutoverError as exc:
            recovery_errors.append(str(exc))
    if workspace.exists() and findmnt_mountpoint(workspace) is None:
        try:
            os.rmdir(workspace)
            recovery_actions.append(f"rmdir {workspace}")
        except OSError as exc:
            recovery_errors.append(f"remove mountpoint failed: {exc}")
    if ebs_copy.exists() and not workspace.exists():
        try:
            os.rename(ebs_copy, workspace)
            recovery_actions.append(f"mv {ebs_copy} {workspace}")
        except OSError as exc:
            recovery_errors.append(f"restore EBS copy failed: {exc}")
    elif not ebs_copy.exists():
        recovery_errors.append(f"EBS copy missing during recovery: {ebs_copy}")
    restored = (
        workspace.exists()
        and not ebs_copy.exists()
        and findmnt_mountpoint(workspace) is None
        and not recovery_errors
    )
    return {
        "attempted": True,
        "status": "restored" if restored else "failed",
        "actions": recovery_actions,
        "errors": recovery_errors,
        "restored_workspace": str(workspace),
        "ebs_copy_exists": ebs_copy.exists(),
    }


def switch_workspace(
    cfg: dict[str, Any],
    manifest: dict[str, Any],
    *,
    apply: bool,
) -> dict[str, Any]:
    workspace = Path(str(cfg["workspace"]))
    ebs_copy = Path(str(cfg["ebs_copy"]))
    actions: list[str] = []
    errors: list[str] = []
    report: dict[str, Any] = {
        "generated_at": now_iso(),
        "tool": "scripts.storage_mount.ec2_cutover switch",
        "apply": apply,
        "dry_run": not apply,
        "workspace": str(workspace),
        "ebs_copy": str(ebs_copy),
        "actions": actions,
        "errors": errors,
    }
    mount_info = findmnt_mountpoint(workspace)
    if ebs_copy.exists() and workspace_mount_matches(cfg, mount_info):
        bind_report = apply_binds(cfg, manifest, apply=apply)
        actions.extend(bind_report["actions"])
        errors.extend(bind_report["errors"])
        verification = verify_state(cfg, manifest)
        report.update(
            status="already_switched",
            bind_report=bind_report,
            verify=verification,
            actions=actions,
            errors=errors,
        )
        return report
    if mount_info is not None:
        errors.append(
            f"workspace is already a mountpoint ({mount_info['fstype']}): {workspace}"
        )
    if ebs_copy.exists():
        errors.append(f"EBS copy path already exists: {ebs_copy}")
    if not workspace.exists() or workspace.is_symlink() or not workspace.is_dir():
        errors.append(f"workspace is not a plain directory: {workspace}")
    if errors:
        report["status"] = "preflight_failed"
        return report
    for entry in manifest["entries"]:
        source = workspace / entry["path"]
        if not source.exists():
            errors.append(f"bind source missing before mv: {entry['path']}")
    if errors:
        report["status"] = "preflight_failed"
        return report

    old_stat = os.lstat(workspace)
    actions.append(f"mv {workspace} {ebs_copy}")
    if apply:
        try:
            os.rename(workspace, ebs_copy)
            workspace.mkdir(mode=stat.S_IMODE(old_stat.st_mode))
            os.chmod(workspace, stat.S_IMODE(old_stat.st_mode))
        except OSError as exc:
            errors.append(f"mv/mkdir failed: {exc}")
            recovery = _recover_failed_switch(cfg, manifest, apply=apply)
            if recovery["status"] == "failed":
                errors.append("switch failure recovery failed")
            report.update(status="mv_failed", recovery=recovery)
            return report
    mount_cmd = [
        "mount",
        "-t",
        str(cfg["mount_type"]),
        "-o",
        str(cfg["mount_options"]),
        str(cfg["mount_source"]),
        str(workspace),
    ]
    try:
        run_command(mount_cmd, apply=apply, actions=actions)
    except CutoverError as exc:
        errors.append(str(exc))
        recovery = _recover_failed_switch(cfg, manifest, apply=apply)
        if recovery["status"] == "failed":
            errors.append("switch failure recovery failed")
        report.update(status="mount_failed", recovery=recovery)
        return report
    if not apply:
        report["status"] = "planned"
        return report
    mount_after = findmnt_mountpoint(workspace)
    if not workspace_mount_matches(cfg, mount_after):
        errors.append(
            f"workspace mount not active as {cfg['mount_type']}/{cfg['mount_source']}: "
            f"{mount_after}"
        )
        recovery = _recover_failed_switch(cfg, manifest, apply=apply)
        if recovery["status"] == "failed":
            errors.append("switch failure recovery failed")
        report.update(status="mount_verification_failed", recovery=recovery)
        return report
    bind_report = apply_binds(cfg, manifest, apply=True)
    actions.extend(bind_report["actions"])
    errors.extend(bind_report["errors"])
    verification = verify_state(cfg, manifest)
    if errors or not verification["ok"]:
        recovery = _recover_failed_switch(cfg, manifest, apply=apply)
        if recovery["status"] == "failed":
            errors.append("switch failure recovery failed")
        report.update(
            status="switch_incomplete",
            bind_report=bind_report,
            verify=verification,
            recovery=recovery,
            actions=actions,
            errors=errors,
        )
        return report
    report.update(
        status="switched",
        bind_report=bind_report,
        verify=verification,
        actions=actions,
        errors=errors,
    )
    return report


def unmount_workspace(
    cfg: dict[str, Any],
    manifest: dict[str, Any],
    *,
    apply: bool,
) -> dict[str, Any]:
    actions: list[str] = []
    errors: list[str] = []
    warnings: list[str] = []
    bind_report = unmount_binds(cfg, manifest, apply=apply)
    actions.extend(bind_report["actions"])
    errors.extend(bind_report["errors"])
    workspace = Path(str(cfg["workspace"]))
    mount_info = findmnt_mountpoint(workspace)
    if mount_info is not None:
        if mount_info["fstype"] != cfg["mount_type"]:
            warnings.append(
                f"workspace mounted with unexpected fstype {mount_info['fstype']}; unmounting anyway"
            )
        try:
            run_command(["umount", str(workspace)], apply=apply, actions=actions)
        except CutoverError as exc:
            errors.append(str(exc))
    return {
        "apply": apply,
        "dry_run": not apply,
        "actions": actions,
        "errors": errors,
        "warnings": warnings,
        "bind_report": bind_report,
    }


def _restore_config_on_rollback(
    cfg: dict[str, Any], *, apply: bool, actions: list[str], errors: list[str]
) -> None:
    fstab = Path(str(cfg["fstab_path"]))
    backup = Path(str(fstab) + ".pre-5069")
    if backup.exists():
        actions.append(f"restore {fstab} from {backup}")
        if apply:
            try:
                shutil.copyfile(backup, fstab)
                backup.unlink()
            except OSError as exc:
                errors.append(f"restore fstab failed: {exc}")
    service = Path(str(cfg["systemd_dir"])) / str(cfg["service_name"])
    if service.exists():
        try:
            text = service.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        if SERVICE_MARKER in text:
            actions.append(f"{cfg['systemctl']} disable {cfg['service_name']}")
            actions.append(f"remove service unit {service}")
            if apply:
                try:
                    run_command(
                        [
                            str(cfg["systemctl"]),
                            "disable",
                            str(cfg["service_name"]),
                        ],
                        apply=True,
                        actions=[],
                    )
                    service.unlink()
                except CutoverError as exc:
                    errors.append(f"disable service unit failed: {exc}")
                except OSError as exc:
                    errors.append(f"remove service unit failed: {exc}")
    if apply and any("restore" in action or "remove service unit" in action for action in actions):
        try:
            run_command(
                [str(cfg["systemctl"]), "daemon-reload"], apply=apply, actions=actions
            )
        except CutoverError as exc:
            errors.append(str(exc))


def rollback_workspace(
    cfg: dict[str, Any],
    manifest: dict[str, Any],
    *,
    apply: bool,
) -> dict[str, Any]:
    workspace = Path(str(cfg["workspace"]))
    ebs_copy = Path(str(cfg["ebs_copy"]))
    actions: list[str] = []
    errors: list[str] = []
    report: dict[str, Any] = {
        "generated_at": now_iso(),
        "tool": "scripts.storage_mount.ec2_cutover rollback",
        "apply": apply,
        "dry_run": not apply,
        "workspace": str(workspace),
        "ebs_copy": str(ebs_copy),
        "actions": actions,
        "errors": errors,
        "bisync_reenabled": False,
    }
    unmount_report = unmount_workspace(cfg, manifest, apply=apply)
    actions.extend(unmount_report["actions"])
    errors.extend(unmount_report["errors"])
    report["warnings"] = unmount_report["warnings"]
    if errors:
        report["status"] = "rollback_blocked"
        return report
    if not apply:
        if ebs_copy.exists():
            actions.append(f"mv {ebs_copy} {workspace}")
            report["status"] = "planned"
        else:
            report["status"] = "already_rolled_back"
        return report
    if ebs_copy.exists():
        preserved = Path(str(workspace) + ".mounted-5069")
        if preserved.exists():
            preserved = Path(
                str(workspace) + ".mounted-5069." + now_iso().replace(":", "").replace("-", "")
            )
        if workspace.exists():
            os.rename(workspace, preserved)
            actions.append(f"mv {workspace} {preserved}")
        os.rename(ebs_copy, workspace)
        actions.append(f"mv {ebs_copy} {workspace}")
        _restore_config_on_rollback(cfg, apply=True, actions=actions, errors=errors)
        report["status"] = "rolled_back" if not errors else "rollback_incomplete"
    elif workspace.exists():
        report["status"] = "already_rolled_back"
    else:
        errors.append(f"both workspace and EBS copy missing: {workspace}")
        report["status"] = "rollback_failed"
    return report


def render_fstab_snippet(cfg: dict[str, Any]) -> str:
    template = (EC2_TEMPLATE_DIR / "s3files.fstab.template").read_text(encoding="utf-8")
    return (
        template.replace("{{mount_source}}", str(cfg["mount_source"]))
        .replace("{{workspace}}", str(cfg["workspace"]))
        .replace("{{mount_type}}", str(cfg["mount_type"]))
        .replace("{{mount_options}}", str(cfg["mount_options"]))
    )


def installed_config_path(cfg: dict[str, Any]) -> Path:
    return Path(str(cfg["config_dir"])) / "5069-cutover.json"


def installed_manifest_path(cfg: dict[str, Any]) -> Path:
    return Path(str(cfg["config_dir"])) / "5069-bind-manifest.json"


def render_service_unit(cfg: dict[str, Any]) -> str:
    template = (EC2_TEMPLATE_DIR / "s3files-bind.service.template").read_text(
        encoding="utf-8"
    )
    return (
        template.replace("{{workspace}}", str(cfg["workspace"]))
        .replace("{{repo_root}}", str(cfg["repo_root"]))
        .replace("{{python}}", str(cfg["python"]))
        .replace("{{config_path}}", str(installed_config_path(cfg)))
    )


def build_bind_manifest(
    *,
    workspace: str | Path,
    out: str | Path,
    ebs_copy: str | Path | None = None,
) -> dict[str, Any]:
    scan = scan_local_tree(workspace, hash_mode="none")
    entries: list[dict[str, Any]] = []
    unsupported: list[dict[str, Any]] = []
    for item in scan["bind_entries"]:
        if item["type"] in ("dir", "file"):
            entries.append(
                {
                    "path": item["path"],
                    "type": item["type"],
                    "category": item["category"],
                    "mode": item.get("mode"),
                }
            )
        else:
            unsupported.append(item)
    entries.sort(key=lambda item: item["path"])
    manifest = {
        "version": 1,
        "generated_at": now_iso(),
        "workspace": str(Path(workspace)),
        "ebs_copy": str(Path(ebs_copy) if ebs_copy else str(Path(workspace)) + ".ebs-5069"),
        "entry_count": len(entries),
        "entries": entries,
        "skipped_unsupported": unsupported,
        "counts": scan["stats"]["bind_categories"],
    }
    validate_bind_manifest(manifest)
    write_json(Path(out), manifest)
    return manifest


def render_config(cfg: dict[str, Any], out_dir: str | Path) -> dict[str, Any]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    snippet = render_fstab_snippet(cfg)
    service = render_service_unit(cfg)
    fstab_snippet_path = out / "fstab.snippet"
    service_path = out / "s3files-bind.service"
    fstab_snippet_path.write_text(snippet, encoding="utf-8")
    service_path.write_text(service, encoding="utf-8")
    return {
        "generated_at": now_iso(),
        "tool": "scripts.storage_mount.ec2_cutover render-config",
        "fstab_snippet": str(fstab_snippet_path),
        "service_unit": str(service_path),
        "workspace": cfg["workspace"],
        "mount_source": cfg["mount_source"],
        "mount_type": cfg["mount_type"],
        "mount_options": cfg["mount_options"],
    }


def install_config(cfg: dict[str, Any], *, apply: bool) -> dict[str, Any]:
    actions: list[str] = []
    errors: list[str] = []
    source_manifest = Path(str(cfg["bind_manifest"]))
    manifest = load_bind_manifest(source_manifest)
    config_dir = Path(str(cfg["config_dir"]))
    installed_cfg_path = installed_config_path(cfg)
    installed_manifest = installed_manifest_path(cfg)
    installed_cfg = {**cfg, "bind_manifest": str(installed_manifest)}
    fstab = Path(str(cfg["fstab_path"]))
    backup = Path(str(fstab) + ".pre-5069")
    service_dir = Path(str(cfg["systemd_dir"]))
    service_path = service_dir / str(cfg["service_name"])
    snippet = render_fstab_snippet(cfg)
    service_unit = render_service_unit(cfg)
    desired_lines = [line for line in snippet.strip().splitlines() if line.strip()]
    marker_line = desired_lines[0] if desired_lines else f"{SERVICE_MARKER} S3 Files mount"
    existing_lines: list[str] = []
    if fstab.exists():
        existing_lines = fstab.read_text(encoding="utf-8").splitlines()
    filtered: list[str] = []
    skip_next = False
    for line in existing_lines:
        if line.strip() == marker_line:
            skip_next = True
            continue
        if skip_next:
            skip_next = False
            if line.strip().startswith(str(cfg["mount_source"]) + " "):
                continue
        if f""" {cfg['workspace']} {cfg['mount_type']} """ in f" {line} ":
            continue
        filtered.append(line)
    new_fstab_text = "\n".join(filtered + desired_lines) + "\n"
    actions.append(f"write installed config {installed_cfg_path}")
    actions.append(f"copy bind manifest to {installed_manifest}")
    actions.append(f"update fstab {fstab} (backup {backup})")
    actions.append(f"write service unit {service_path}")
    actions.append(f"{cfg['systemctl']} daemon-reload")
    actions.append(f"{cfg['systemctl']} enable {cfg['service_name']}")
    if apply:
        try:
            config_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source_manifest, installed_manifest)
            installed_cfg_path.write_text(
                json.dumps(installed_cfg, ensure_ascii=False, indent=2, sort_keys=True)
                + "\n",
                encoding="utf-8",
            )
            if fstab.exists() and not backup.exists():
                shutil.copyfile(fstab, backup)
            fstab.parent.mkdir(parents=True, exist_ok=True)
            fstab.write_text(new_fstab_text, encoding="utf-8")
            service_dir.mkdir(parents=True, exist_ok=True)
            service_path.write_text(service_unit, encoding="utf-8")
            run_command(
                [str(cfg["systemctl"]), "daemon-reload"], apply=apply, actions=[]
            )
            run_command(
                [str(cfg["systemctl"]), "enable", str(cfg["service_name"])],
                apply=apply,
                actions=[],
            )
        except Exception as exc:
            errors.append(f"install config failed: {exc}")
    return {
        "generated_at": now_iso(),
        "tool": "scripts.storage_mount.ec2_cutover install-config",
        "apply": apply,
        "dry_run": not apply,
        "actions": actions,
        "errors": errors,
        "installed_config": str(installed_cfg_path),
        "installed_bind_manifest": str(installed_manifest),
        "service_unit": str(service_path),
        "fstab": str(fstab),
        "bind_entries": len(manifest["entries"]),
        "fstab_snippet": snippet.strip(),
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="T5 EC2 S3 Files mv/mount/bind/rollback tooling (dry-run default)."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    build_manifest = sub.add_parser("build-bind-manifest")
    build_manifest.add_argument("--workspace", default="/Users/roy/luohy15")
    build_manifest.add_argument("--ebs-copy", default=None)
    build_manifest.add_argument("--out", required=True)

    render = sub.add_parser("render-config")
    render.add_argument("--config", required=True)
    render.add_argument("--out-dir", required=True)

    install = sub.add_parser("install-config")
    install.add_argument("--config", required=True)
    install.add_argument("--apply", action="store_true")
    install.add_argument("--dry-run", action="store_true")

    switch = sub.add_parser("switch")
    switch.add_argument("--config", required=True)
    switch.add_argument("--apply", action="store_true")
    switch.add_argument("--dry-run", action="store_true")

    for name in ("preflight", "bind-apply", "bind-umount", "verify", "status"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--config", required=True)
        cmd.add_argument("--apply", action="store_true")
        cmd.add_argument("--dry-run", action="store_true")

    unmount = sub.add_parser("unmount")
    unmount.add_argument("--config", required=True)
    unmount.add_argument("--apply", action="store_true")
    unmount.add_argument("--dry-run", action="store_true")

    rollback = sub.add_parser("rollback")
    rollback.add_argument("--config", required=True)
    rollback.add_argument("--apply", action="store_true")
    rollback.add_argument("--dry-run", action="store_true")
    return parser


def _print_report(report: dict[str, Any]) -> None:
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "build-bind-manifest":
        manifest = build_bind_manifest(
            workspace=args.workspace, out=args.out, ebs_copy=args.ebs_copy
        )
        _print_report(
            {
                "generated_at": manifest["generated_at"],
                "tool": "scripts.storage_mount.ec2_cutover build-bind-manifest",
                "out": args.out,
                "entry_count": manifest["entry_count"],
                "counts": manifest["counts"],
                "skipped_unsupported": len(manifest["skipped_unsupported"]),
            }
        )
        return 0
    if args.command == "render-config":
        cfg = load_config(args.config)
        report = render_config(cfg, args.out_dir)
        _print_report(report)
        return 0
    try:
        cfg = load_config(args.config)
    except CutoverError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2
    if args.command == "install-config":
        apply = bool(args.apply and not args.dry_run)
        report = install_config(cfg, apply=apply)
        _print_report(report)
        return 1 if report["errors"] else 0
    try:
        manifest = load_bind_manifest(str(cfg["bind_manifest"]))
    except (CutoverError, OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2
    if args.command == "switch":
        apply = bool(args.apply and not args.dry_run)
        report = switch_workspace(cfg, manifest, apply=apply)
        _print_report(report)
        if report["status"] == "planned":
            return 0
        verify_ok = bool(report.get("verify", {}).get("ok"))
        return (
            0
            if report["status"] in {"switched", "already_switched"}
            and not report["errors"]
            and verify_ok
            else 1
        )
    if args.command == "preflight":
        report = preflight_state(cfg, manifest)
        _print_report(report)
        return 0 if report["ok"] else 1
    if args.command == "bind-apply":
        apply = bool(args.apply and not args.dry_run)
        mount_info = findmnt_mountpoint(cfg["workspace"])
        if mount_info is None and apply:
            _print_report(
                {
                    "error": f"workspace not mounted: {cfg['workspace']}",
                    "apply": True,
                }
            )
            return 1
        report = apply_binds(cfg, manifest, apply=apply)
        report["generated_at"] = now_iso()
        report["tool"] = "scripts.storage_mount.ec2_cutover bind-apply"
        if apply:
            report["verify"] = verify_state(cfg, manifest)
        _print_report(report)
        return 1 if report["errors"] else 0
    if args.command == "bind-umount":
        apply = bool(args.apply and not args.dry_run)
        report = unmount_binds(cfg, manifest, apply=apply)
        report["generated_at"] = now_iso()
        report["tool"] = "scripts.storage_mount.ec2_cutover bind-umount"
        _print_report(report)
        return 1 if report["errors"] else 0
    if args.command == "verify":
        report = verify_state(cfg, manifest)
        report["generated_at"] = now_iso()
        report["tool"] = "scripts.storage_mount.ec2_cutover verify"
        _print_report(report)
        return 0 if report["ok"] else 1
    if args.command == "status":
        workspace = Path(str(cfg["workspace"]))
        ebs = Path(str(cfg["ebs_copy"]))
        report = {
            "generated_at": now_iso(),
            "tool": "scripts.storage_mount.ec2_cutover status",
            "workspace": str(workspace),
            "workspace_exists": workspace.exists(),
            "ebs_copy": str(ebs),
            "ebs_copy_exists": ebs.exists(),
            "mount": findmnt_mountpoint(workspace),
            "verify": verify_state(cfg, manifest),
        }
        _print_report(report)
        return 0
    if args.command == "unmount":
        apply = bool(args.apply and not args.dry_run)
        report = unmount_workspace(cfg, manifest, apply=apply)
        report["generated_at"] = now_iso()
        report["tool"] = "scripts.storage_mount.ec2_cutover unmount"
        _print_report(report)
        return 1 if report["errors"] else 0
    if args.command == "rollback":
        apply = bool(args.apply and not args.dry_run)
        report = rollback_workspace(cfg, manifest, apply=apply)
        _print_report(report)
        return 0 if report["status"] in {"planned", "rolled_back", "already_rolled_back"} else 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
