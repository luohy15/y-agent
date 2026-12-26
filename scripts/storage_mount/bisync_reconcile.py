"""T3: bisync disable, one-time reconcile upload/stale plan, stale socket cleanup.

All mutating actions are dry-run unless ``--apply`` / ``--apply-uploads`` is
given.  This task implementation never runs the production disable, uploads,
or socket cleanup; pilot/formal execution is separately authorized under T6.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import os
import re
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .backfill_metadata import RateLimiter
from .common import append_jsonl, now_iso, read_jsonl, write_json, write_jsonl
from .rules import classify_path, normalize_rel

WORKSPACE_ROOT = Path("/Users/roy/luohy15")
DEFAULT_SYNC_SCRIPT = WORKSPACE_ROOT / "scripts" / "sync.sh"
DEFAULT_SOCKETS = (
    "assets/3624-latency-tail/pgsock/.s.PGSQL.55624",
    "assets/3628-latency-tail/pgsock/.s.PGSQL.55628",
)
MARKER = "DISABLED_BY_TODO_5069"

SYNC_STUB = f"""#!/bin/bash
# {MARKER}: bisync entry disabled for the S3 Files workspace cutover.
# Original script preserved at scripts/sync.sh.pre-5069; .sync-filter untouched.
case "${{1:-bisync}}" in
  agents)
    shift
    exec y skills publish "$@"
    ;;
  *)
    echo "bisync sync entry disabled by todo 5069: ${{1:-bisync}}" >&2
    exit 78
    ;;
esac
"""


def _run_y_routine_get(y_bin: str, routine_id: str) -> dict[str, Any]:
    try:
        result = subprocess.run(
            [y_bin, "routine", "get", routine_id],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return {"ok": False, "enabled": None, "error": str(exc), "output": ""}
    output = result.stdout + result.stderr
    match = re.search(r"^\s*Enabled:\s*(\S+)", output, re.MULTILINE)
    enabled = None
    if match:
        enabled = match.group(1).strip().lower() in {"yes", "true", "enabled", "1"}
    return {
        "ok": result.returncode == 0 and enabled is not None,
        "enabled": enabled,
        "returncode": result.returncode,
        "output": output.strip(),
    }


def sync_script_state(sync_script: str | Path, backup_suffix: str = ".pre-5069") -> dict[str, Any]:
    path = Path(sync_script)
    backup = Path(str(path) + backup_suffix)
    exists = path.exists()
    text = path.read_text(encoding="utf-8", errors="replace") if exists else ""
    disabled = MARKER in text
    return {
        "path": str(path),
        "exists": exists,
        "disabled": disabled,
        "state": "disabled" if disabled else ("original" if exists else "missing"),
        "backup_path": str(backup),
        "backup_exists": backup.exists(),
    }


def find_rclone_processes() -> list[str]:
    try:
        result = subprocess.run(
            ["ps", "-eo", "pid=,args="],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return []
    matches: list[str] = []
    for line in result.stdout.splitlines():
        if "rclone" not in line:
            continue
        if re.search(r"\brclone\b", line) and re.search(
            r"\b(bisync|copy|sync|move|copyto|copyfrom|delete|resync)\b", line
        ):
            matches.append(line.strip())
    return matches


def _socket_active(path: Path) -> bool:
    try:
        unix_table = Path("/proc/net/unix").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return str(path) in unix_table


def socket_status(workspace_root: str | Path, rel_path: str) -> dict[str, Any]:
    root = Path(workspace_root)
    rel = normalize_rel(rel_path)
    path = root / rel
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return {
            "path": rel,
            "absolute": str(path),
            "exists": False,
            "is_socket": False,
            "active": False,
        }
    is_socket = stat.S_ISSOCK(st.st_mode)
    return {
        "path": rel,
        "absolute": str(path),
        "exists": True,
        "is_socket": is_socket,
        "active": _socket_active(path) if is_socket else False,
    }


def disable_bisync(
    *,
    sync_script: str | Path,
    y_bin: str = "y",
    routine_id: str = "859096",
    apply: bool = False,
    backup_suffix: str = ".pre-5069",
    routine_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    script = Path(sync_script)
    backup = Path(str(script) + backup_suffix)
    routine = routine_state if routine_state is not None else _run_y_routine_get(y_bin, routine_id)
    report: dict[str, Any] = {
        "generated_at": now_iso(),
        "tool": "scripts.storage_mount.bisync_reconcile disable",
        "apply": apply,
        "dry_run": not apply,
        "routine": {"id": routine_id, **routine},
        "sync_script": sync_script_state(script, backup_suffix),
        "actions": [],
        "errors": [],
    }
    if not routine.get("ok"):
        report["errors"].append(f"routine inspect failed: {routine.get('error') or routine.get('output')}")
    elif routine.get("enabled"):
        report["actions"].append(f"disable routine {routine_id}")
        if apply:
            try:
                result = subprocess.run(
                    [y_bin, "routine", "disable", routine_id],
                    capture_output=True,
                    text=True,
                    check=False,
                )
            except OSError as exc:
                report["errors"].append(f"routine disable failed: {exc}")
            else:
                if result.returncode != 0:
                    report["errors"].append(
                        f"routine disable failed: {result.stdout}{result.stderr}".strip()
                    )
                else:
                    report["routine_disabled"] = True
        else:
            report["routine_disabled"] = False
    else:
        report["routine_disabled"] = True
        report["actions"].append(f"routine {routine_id} already disabled")

    state = sync_script_state(script, backup_suffix)
    if not state["exists"]:
        report["errors"].append(f"sync script missing: {script}")
    elif state["disabled"]:
        report["actions"].append(f"sync script already disabled: {script}")
    else:
        report["actions"].append(f"write disabled stub for {script} (backup {backup})")
        if apply:
            original = script.read_bytes()
            mode = stat.S_IMODE(os.lstat(script).st_mode)
            if not backup.exists():
                backup.write_bytes(original)
                os.chmod(backup, mode)
            script.write_text(SYNC_STUB, encoding="utf-8")
            os.chmod(script, mode)

    processes = find_rclone_processes()
    report["rclone_processes"] = processes
    if processes:
        report["errors"].append("active rclone bisync/copy process detected")
    report["sync_script"] = sync_script_state(script, backup_suffix)
    return report


def build_reconcile_plan(
    diff_records: list[dict[str, Any]],
    local_entries: list[dict[str, Any]],
) -> dict[str, Any]:
    local_by_path = {entry["path"]: entry for entry in local_entries}
    upload_plan: list[dict[str, Any]] = []
    stale_list: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for diff in diff_records:
        path = str(diff.get("path") or "")
        kind = diff.get("kind")
        if kind in ("missing", "changed"):
            entry = local_by_path.get(path)
            if entry is None or entry.get("type") != "file":
                skipped.append({"path": path, "reason": "not_a_local_file"})
                continue
            category = classify_path(path)
            if category != "included":
                skipped.append({"path": path, "reason": f"category_{category}"})
                continue
            upload_plan.append(
                {
                    "path": path,
                    "kind": kind,
                    "reason": diff.get("reason"),
                    "category": category,
                    "local": entry,
                    "bucket": diff.get("bucket"),
                }
            )
        elif kind in ("stale", "stale_marker"):
            stale_list.append(
                {
                    "path": path,
                    "kind": kind,
                    "reason": diff.get("reason"),
                    "bucket": diff.get("bucket"),
                    "delete_default": False,
                    "action": "retain_no_delete_without_separate_authorization",
                }
            )
    return {
        "upload_plan": sorted(upload_plan, key=lambda item: item["path"]),
        "stale_list": sorted(stale_list, key=lambda item: item["path"]),
        "skipped": skipped,
        "counts": {
            "upload_plan": len(upload_plan),
            "upload_bytes": sum(int(item["local"].get("size") or 0) for item in upload_plan),
            "stale_list": len(stale_list),
            "stale_bytes": sum(
                int((item.get("bucket") or {}).get("size") or 0) for item in stale_list
            ),
            "skipped": len(skipped),
        },
    }


def _is_not_found(exc: Exception) -> bool:
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return False
    code = str(response.get("Error", {}).get("Code", ""))
    return code in {"404", "NoSuchKey", "NotFound"}


def _head(client: Any, bucket: str, key: str) -> dict[str, Any] | None:
    try:
        return client.head_object(Bucket=bucket, Key=key)
    except Exception as exc:
        if _is_not_found(exc):
            return None
        raise


def _apply_one_upload(
    client: Any,
    bucket: str,
    item: dict[str, Any],
    *,
    local_root: Path,
    limiter: RateLimiter,
) -> dict[str, Any]:
    path = str(item["path"])
    entry = item["local"]
    category = classify_path(path)
    result: dict[str, Any] = {
        "path": path,
        "kind": item.get("kind"),
        "bucket": bucket,
        "status": "planned",
        "etag": None,
        "version_id": None,
        "error": None,
        "timestamp": now_iso(),
    }
    if category != "included":
        result.update(status="refused", error=f"category_{category}")
        return result
    if entry.get("type") != "file":
        result.update(status="refused", error="not_a_file")
        return result
    local_path = (local_root / path).resolve()
    root_resolved = local_root.resolve()
    if root_resolved not in local_path.parents:
        result.update(status="refused", error="path_escape")
        return result
    if local_path.is_symlink() or not local_path.is_file():
        result.update(status="refused", error="not_a_regular_file")
        return result
    try:
        limiter.wait()
        existing = _head(client, bucket, path)
        existing_meta = (existing or {}).get("Metadata") or {}
        metadata = {str(k): str(v) for k, v in existing_meta.items()}
        for key in list(metadata):
            if key.lower() == "mtime":
                metadata.pop(key)
        metadata["mtime"] = str(entry.get("mtime") or "")
        content_type = (
            existing.get("ContentType")
            if existing is not None
            else mimetypes.guess_type(path)[0]
        ) or "application/octet-stream"
        size = local_path.stat().st_size
        if size <= 8 * 1024 * 1024:
            limiter.wait()
            data = local_path.read_bytes()
            response = client.put_object(
                Bucket=bucket,
                Key=path,
                Body=data,
                Metadata=metadata,
                ContentType=content_type,
            )
            result["etag"] = str(response.get("ETag", "")).strip('"') or None
            result["version_id"] = response.get("VersionId")
        else:
            limiter.wait()
            client.upload_file(
                str(local_path),
                bucket,
                path,
                ExtraArgs={"Metadata": metadata, "ContentType": content_type},
            )
            head = _head(client, bucket, path)
            if head:
                result["etag"] = str(head.get("ETag", "")).strip('"') or None
                result["version_id"] = head.get("VersionId")
        result["status"] = "uploaded"
        return result
    except Exception as exc:
        result.update(status="error", error=f"{type(exc).__name__}: {exc}")
        return result


def run_reconcile(
    client: Any | None,
    *,
    local_root: str | Path,
    diff_records: list[dict[str, Any]],
    local_entries: list[dict[str, Any]],
    bucket: str = "luohy15",
    out_dir: str | Path,
    apply_uploads: bool = False,
    checkpoint_path: str | Path | None = None,
    resume: bool = False,
    workers: int = 1,
    max_requests_per_second: float = 0.0,
) -> dict[str, Any]:
    plan = build_reconcile_plan(diff_records, local_entries)
    out = Path(out_dir)
    upload_plan_path = out / "upload-plan.jsonl"
    stale_list_path = out / "stale-list.jsonl"
    write_jsonl(upload_plan_path, plan["upload_plan"])
    write_jsonl(stale_list_path, plan["stale_list"])
    checkpoint_latest: dict[str, dict[str, Any]] = {}
    if checkpoint_path:
        for record in read_jsonl(Path(checkpoint_path)):
            if record.get("path"):
                checkpoint_latest[record["path"]] = record
    limiter = RateLimiter(max_requests_per_second)
    checkpoint_lock = threading.Lock()
    results: list[dict[str, Any]] = []
    started = time.monotonic()
    if apply_uploads and client is None:
        raise ValueError("apply_uploads requires an S3 client")
    if not apply_uploads:
        for item in plan["upload_plan"]:
            results.append(
                {
                    "path": item["path"],
                    "kind": item["kind"],
                    "bucket": bucket,
                    "status": "planned",
                    "error": None,
                    "timestamp": now_iso(),
                }
            )
    else:

        def handle(item: dict[str, Any]) -> None:
            path = str(item["path"])
            entry = item["local"]
            digest = hashlib.sha256(
                json.dumps(
                    {
                        "path": path,
                        "md5": entry.get("md5"),
                        "size": entry.get("size"),
                        "mtime_ns": entry.get("mtime_ns"),
                    },
                    sort_keys=True,
                ).encode("utf-8")
            ).hexdigest()
            previous = checkpoint_latest.get(path)
            if (
                resume
                and previous is not None
                and previous.get("status") == "uploaded"
                and previous.get("input_digest") == digest
            ):
                results.append(
                    {
                        "path": path,
                        "kind": item.get("kind"),
                        "bucket": bucket,
                        "status": "skipped_checkpoint",
                        "error": None,
                        "timestamp": now_iso(),
                    }
                )
                return
            result = _apply_one_upload(
                client,
                bucket,
                item,
                local_root=Path(local_root),
                limiter=limiter,
            )
            result["input_digest"] = digest
            if checkpoint_path:
                with checkpoint_lock:
                    append_jsonl(Path(checkpoint_path), result)
            results.append(result)

        if workers > 1:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                list(pool.map(handle, plan["upload_plan"]))
        else:
            for item in plan["upload_plan"]:
                handle(item)
    statuses: dict[str, int] = {}
    errors: list[dict[str, Any]] = []
    for result in results:
        status = str(result.get("status"))
        statuses[status] = statuses.get(status, 0) + 1
        if result.get("error"):
            errors.append(
                {
                    "path": result.get("path"),
                    "status": status,
                    "error": result.get("error"),
                }
            )
    summary = {
        "generated_at": now_iso(),
        "tool": "scripts.storage_mount.bisync_reconcile reconcile",
        "bucket": bucket,
        "apply_uploads": apply_uploads,
        "dry_run": not apply_uploads,
        "counts": plan["counts"],
        "statuses": dict(sorted(statuses.items())),
        "stale_deleted": 0,
        "errors": errors,
        "error_count": len(errors),
        "artifacts": {
            "upload_plan": str(upload_plan_path),
            "stale_list": str(stale_list_path),
        },
        "elapsed_sec": round(time.monotonic() - started, 3),
    }
    write_json(out / "reconcile-apply-report.json", summary)
    return summary


def clean_stale_sockets(
    *,
    workspace_root: str | Path = WORKSPACE_ROOT,
    targets: tuple[str, ...] | list[str] = DEFAULT_SOCKETS,
    apply: bool = False,
) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    errors: list[str] = []
    for rel in targets:
        status = socket_status(workspace_root, rel)
        item = dict(status)
        if not status["exists"]:
            item["action"] = "missing"
        elif not status["is_socket"]:
            item["action"] = "refused"
            errors.append(f"not a unix socket: {status['path']}")
        elif status["active"]:
            item["action"] = "refused"
            errors.append(f"socket appears active: {status['path']}")
        else:
            item["action"] = "deleted" if apply else "planned_delete"
            if apply:
                try:
                    os.unlink(status["absolute"])
                except OSError as exc:
                    item["action"] = "error"
                    errors.append(f"unlink failed for {status['path']}: {exc}")
        items.append(item)
    return {
        "generated_at": now_iso(),
        "tool": "scripts.storage_mount.bisync_reconcile clean-sockets",
        "apply": apply,
        "dry_run": not apply,
        "items": items,
        "errors": errors,
        "error_count": len(errors),
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="T3 bisync disable / reconcile / stale socket cleanup (dry-run default)."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="read-only bisync/socket state")
    status.add_argument("--sync-script", default=str(DEFAULT_SYNC_SCRIPT))
    status.add_argument("--routine-id", default="859096")
    status.add_argument("--y-bin", default="y")
    status.add_argument("--workspace-root", default=str(WORKSPACE_ROOT))
    status.add_argument("--socket", action="append", default=None)

    disable = sub.add_parser("disable", help="disable routine and sync.sh entry")
    disable.add_argument("--sync-script", default=str(DEFAULT_SYNC_SCRIPT))
    disable.add_argument("--routine-id", default="859096")
    disable.add_argument("--y-bin", default="y")
    disable.add_argument("--apply", action="store_true")
    disable.add_argument("--dry-run", action="store_true")

    reconcile = sub.add_parser("reconcile", help="plan/apply missing+changed uploads")
    reconcile.add_argument("--local-root", default=str(WORKSPACE_ROOT))
    reconcile.add_argument("--local-manifest", required=True)
    reconcile.add_argument("--diff", required=True)
    reconcile.add_argument("--bucket", default="luohy15")
    reconcile.add_argument("--out-dir", required=True)
    reconcile.add_argument("--apply-uploads", action="store_true")
    reconcile.add_argument("--dry-run", action="store_true")
    reconcile.add_argument("--checkpoint", default=None)
    reconcile.add_argument("--resume", action="store_true")
    reconcile.add_argument("--workers", type=int, default=1)
    reconcile.add_argument("--max-requests-per-second", type=float, default=0.0)
    reconcile.add_argument("--profile", default=None)
    reconcile.add_argument("--region", default="us-east-1")
    reconcile.add_argument("--endpoint-url", default=None)

    sockets = sub.add_parser("clean-sockets", help="clean the two stale sockets")
    sockets.add_argument("--workspace-root", default=str(WORKSPACE_ROOT))
    sockets.add_argument("--socket", action="append", default=None)
    sockets.add_argument("--apply", action="store_true")
    sockets.add_argument("--dry-run", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "status":
        routine = _run_y_routine_get(args.y_bin, args.routine_id)
        sockets = args.socket or list(DEFAULT_SOCKETS)
        report = {
            "generated_at": now_iso(),
            "tool": "scripts.storage_mount.bisync_reconcile status",
            "routine": {"id": args.routine_id, **routine},
            "sync_script": sync_script_state(args.sync_script),
            "rclone_processes": find_rclone_processes(),
            "stale_sockets": [socket_status(args.workspace_root, rel) for rel in sockets],
        }
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        return 0
    if args.command == "disable":
        report = disable_bisync(
            sync_script=args.sync_script,
            y_bin=args.y_bin,
            routine_id=args.routine_id,
            apply=bool(args.apply and not args.dry_run),
        )
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        return 1 if report["errors"] else 0
    if args.command == "reconcile":
        diff_records = read_jsonl(Path(args.diff))
        local_entries = read_jsonl(Path(args.local_manifest))
        client = None
        if args.apply_uploads and not args.dry_run:
            import boto3

            session = boto3.Session(profile_name=args.profile, region_name=args.region)
            client = session.client("s3", endpoint_url=args.endpoint_url)
        summary = run_reconcile(
            client,
            local_root=args.local_root,
            diff_records=diff_records,
            local_entries=local_entries,
            bucket=args.bucket,
            out_dir=args.out_dir,
            apply_uploads=bool(args.apply_uploads and not args.dry_run),
            checkpoint_path=args.checkpoint,
            resume=args.resume,
            workers=max(1, args.workers),
            max_requests_per_second=args.max_requests_per_second,
        )
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
        return 1 if summary["error_count"] else 0
    if args.command == "clean-sockets":
        targets = args.socket or list(DEFAULT_SOCKETS)
        report = clean_stale_sockets(
            workspace_root=args.workspace_root,
            targets=targets,
            apply=bool(args.apply and not args.dry_run),
        )
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        return 1 if report["error_count"] else 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
