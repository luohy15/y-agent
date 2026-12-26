"""T2: idempotent POSIX metadata backfill for todo 5069.

Dry-run is the default.  Writes happen only with ``--apply``:
- included files get a server-side COPY to themselves with
  MetadataDirective=REPLACE, merging existing metadata and preserving content
  headers, plus the three POSIX metadata keys;
- included directories get a 0-byte marker key ending in ``/`` (PUT when
  missing, COPY-to-self when present) with directory permissions;
- reserved / historical / sensitive / excluded keys are refused even if they
  appear in an edited manifest.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .common import append_jsonl, now_iso, read_jsonl, write_json
from .rules import classify_path

PRESERVE_FIELDS = (
    "ContentType",
    "ContentDisposition",
    "CacheControl",
    "ContentEncoding",
    "ContentLanguage",
    "Expires",
    "WebsiteRedirectLocation",
)


class RateLimiter:
    def __init__(self, max_requests_per_second: float = 0.0) -> None:
        self.interval = (
            1.0 / max_requests_per_second if max_requests_per_second > 0 else 0.0
        )
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self) -> None:
        if self.interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            target = max(now, self._next)
            self._next = target + self.interval
        delay = target - time.monotonic()
        if delay > 0:
            time.sleep(delay)


def _is_not_found(exc: Exception) -> bool:
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return False
    code = str(response.get("Error", {}).get("Code", ""))
    return code in {"404", "NoSuchKey", "NotFound"}


def _case_get(mapping: dict[str, Any] | None, key: str) -> Any:
    if not mapping:
        return None
    lower = key.lower()
    for existing_key, value in mapping.items():
        if str(existing_key).lower() == lower:
            return value
    return None


def _remove_case_key(mapping: dict[str, Any], key: str) -> None:
    lower = key.lower()
    for existing_key in list(mapping):
        if str(existing_key).lower() == lower:
            mapping.pop(existing_key)


def posix_mode_string(entry: dict[str, Any]) -> str:
    kind = entry.get("type")
    if kind == "file":
        type_bits = 0o100000
    elif kind == "dir":
        type_bits = 0o040000
    elif kind == "symlink":
        type_bits = 0o120000
    else:
        type_bits = 0
    mode = int(str(entry.get("mode") or "0"), 8) & 0o7777
    return f"{type_bits | mode:07o}"


def desired_metadata(
    entry: dict[str, Any],
    existing_meta: dict[str, Any] | None,
    uid: int,
    gid: int,
    keys: dict[str, str],
) -> dict[str, str]:
    metadata = {
        str(key): str(value) for key, value in (existing_meta or {}).items()
    }
    _remove_case_key(metadata, keys["owner"])
    _remove_case_key(metadata, keys["group"])
    _remove_case_key(metadata, keys["permissions"])
    metadata[keys["owner"]] = str(uid)
    metadata[keys["group"]] = str(gid)
    metadata[keys["permissions"]] = posix_mode_string(entry)
    if _case_get(metadata, "mtime") is None:
        mtime = entry.get("mtime")
        if mtime:
            metadata["mtime"] = str(mtime)
    return metadata


def metadata_matches(
    existing_meta: dict[str, Any] | None,
    desired: dict[str, str],
    keys: dict[str, str],
) -> bool:
    for key in (keys["owner"], keys["group"], keys["permissions"]):
        if str(_case_get(existing_meta, key)) != str(desired[key]):
            return False
    desired_mtime = _case_get(desired, "mtime")
    if desired_mtime is not None:
        if str(_case_get(existing_meta, "mtime")) != str(desired_mtime):
            return False
    return True


def input_digest(entry: dict[str, Any], uid: int, gid: int) -> str:
    payload = {
        "path": entry.get("path"),
        "type": entry.get("type"),
        "mode": entry.get("mode"),
        "size": entry.get("size"),
        "mtime_ns": entry.get("mtime_ns"),
        "mtime": entry.get("mtime"),
        "sha256": entry.get("sha256"),
        "uid": uid,
        "gid": gid,
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def _head(client: Any, bucket: str, key: str) -> dict[str, Any] | None:
    try:
        return client.head_object(Bucket=bucket, Key=key)
    except Exception as exc:
        if _is_not_found(exc):
            return None
        raise


def _copy_args(head: dict[str, Any]) -> dict[str, Any]:
    args: dict[str, Any] = {}
    for field in PRESERVE_FIELDS:
        if head.get(field) is not None:
            args[field] = head[field]
    return args


def process_entry(
    client: Any,
    bucket: str,
    entry: dict[str, Any],
    *,
    uid: int,
    gid: int,
    keys: dict[str, str],
    dry_run: bool,
    limiter: RateLimiter,
    dir_content_type: str,
    checkpoint_entry: dict[str, Any] | None,
    resume: bool,
) -> dict[str, Any]:
    path = str(entry.get("path") or "")
    kind = entry.get("type")
    category = classify_path(path, is_dir=(kind == "dir"))
    digest = input_digest(entry, uid, gid)
    result: dict[str, Any] = {
        "path": path,
        "type": kind,
        "bucket": bucket,
        "category": category,
        "input_digest": digest,
        "dry_run": dry_run,
        "head_calls": 0,
        "copy_calls": 0,
        "put_calls": 0,
        "etag": None,
        "version_id": None,
        "desired_metadata": None,
        "error": None,
        "timestamp": now_iso(),
    }
    if category != "included":
        result.update(action="refused", status="refused", reason=f"category_{category}")
        return result
    if (
        resume
        and checkpoint_entry is not None
        and checkpoint_entry.get("status") == "done"
        and checkpoint_entry.get("input_digest") == digest
    ):
        result.update(
            action="skip_checkpoint",
            status="skipped",
            reason="checkpoint_done",
            etag=checkpoint_entry.get("etag"),
            version_id=checkpoint_entry.get("version_id"),
        )
        return result
    if kind not in ("file", "dir"):
        result.update(
            action="skip_unsupported", status="skipped", reason=f"type_{kind}"
        )
        return result
    key = path + "/" if kind == "dir" else path
    result["key"] = key
    try:
        limiter.wait()
        result["head_calls"] += 1
        head = _head(client, bucket, key)
        existing_meta = (head or {}).get("Metadata") or {}
        desired = desired_metadata(entry, existing_meta, uid, gid, keys)
        result["desired_metadata"] = desired
        if head is not None:
            result["etag"] = str(head.get("ETag", "")).strip('"') or None
            result["version_id"] = head.get("VersionId")
        if kind == "file" and head is None:
            result.update(
                action="missing_object",
                status="skipped",
                reason="object_missing_run_reconcile_first",
            )
            return result
        if head is not None and metadata_matches(existing_meta, desired, keys):
            result.update(action="skip", status="skipped", reason="metadata_match")
            return result
        action = (
            "create_marker"
            if kind == "dir" and head is None
            else ("copy_marker" if kind == "dir" else "copy_file")
        )
        result["action"] = action
        if dry_run:
            result["status"] = "planned"
            return result
        if action == "create_marker":
            limiter.wait()
            result["put_calls"] += 1
            response = client.put_object(
                Bucket=bucket,
                Key=key,
                Body=b"",
                Metadata=desired,
                ContentType=dir_content_type,
            )
            result["etag"] = str(response.get("ETag", "")).strip('"') or None
            result["version_id"] = response.get("VersionId")
        else:
            args = _copy_args(head or {})
            limiter.wait()
            result["copy_calls"] += 1
            response = client.copy_object(
                Bucket=bucket,
                Key=key,
                CopySource={"Bucket": bucket, "Key": key},
                Metadata=desired,
                MetadataDirective="REPLACE",
                **args,
            )
            copy_result = response.get("CopyObjectResult") or {}
            result["etag"] = str(copy_result.get("ETag", "")).strip('"') or None
            result["version_id"] = response.get("VersionId")
        result["status"] = "done"
        return result
    except Exception as exc:
        result.update(
            action=result.get("action") or "error",
            status="error",
            error=f"{type(exc).__name__}: {exc}",
        )
        return result


def run_backfill(
    client: Any,
    *,
    bucket: str,
    entries: list[dict[str, Any]],
    uid: int = 1001,
    gid: int = 1001,
    keys: dict[str, str] | None = None,
    dry_run: bool = True,
    checkpoint_path: str | Path | None = None,
    resume: bool = False,
    workers: int = 1,
    max_requests_per_second: float = 0.0,
    max_objects: int | None = None,
    dir_content_type: str = "application/x-directory",
) -> dict[str, Any]:
    keys = keys or {
        "owner": "file-owner",
        "group": "file-group",
        "permissions": "file-permissions",
    }
    selected = list(entries)
    if max_objects is not None:
        selected = selected[:max_objects]
    checkpoint_latest: dict[str, dict[str, Any]] = {}
    if checkpoint_path:
        for record in read_jsonl(Path(checkpoint_path)):
            path = record.get("path")
            if not path:
                continue
            previous = checkpoint_latest.get(path)
            if (
                previous is not None
                and previous.get("status") == "done"
                and previous.get("input_digest") == record.get("input_digest")
                and record.get("status") in ("done", "skipped")
            ):
                continue
            checkpoint_latest[path] = record
    limiter = RateLimiter(max_requests_per_second)
    checkpoint_lock = threading.Lock()
    results: list[dict[str, Any]] = []
    started = time.monotonic()

    def handle(entry: dict[str, Any]) -> None:
        result = process_entry(
            client,
            bucket,
            entry,
            uid=uid,
            gid=gid,
            keys=keys,
            dry_run=dry_run,
            limiter=limiter,
            dir_content_type=dir_content_type,
            checkpoint_entry=checkpoint_latest.get(str(entry.get("path") or "")),
            resume=resume,
        )
        if checkpoint_path and not dry_run:
            with checkpoint_lock:
                append_jsonl(Path(checkpoint_path), result)
        results.append(result)

    if workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(handle, selected))
    else:
        for entry in selected:
            handle(entry)

    action_counts: dict[str, int] = {}
    status_counts: dict[str, int] = {}
    errors: list[dict[str, Any]] = []
    for result in results:
        action_counts[str(result.get("action"))] = (
            action_counts.get(str(result.get("action")), 0) + 1
        )
        status_counts[str(result.get("status"))] = (
            status_counts.get(str(result.get("status")), 0) + 1
        )
        if result.get("error"):
            errors.append(
                {
                    "path": result.get("path"),
                    "action": result.get("action"),
                    "error": result.get("error"),
                }
            )
    summary: dict[str, Any] = {
        "generated_at": now_iso(),
        "tool": "scripts.storage_mount.backfill_metadata",
        "bucket": bucket,
        "dry_run": dry_run,
        "resume": resume,
        "workers": workers,
        "max_requests_per_second": max_requests_per_second,
        "uid": uid,
        "gid": gid,
        "metadata_keys": keys,
        "dir_content_type": dir_content_type,
        "targets": len(selected),
        "actions": dict(sorted(action_counts.items())),
        "statuses": dict(sorted(status_counts.items())),
        "requests": {
            "head": sum(int(result.get("head_calls") or 0) for result in results),
            "copy": sum(int(result.get("copy_calls") or 0) for result in results),
            "put": sum(int(result.get("put_calls") or 0) for result in results),
        },
        "checkpoint": str(checkpoint_path) if checkpoint_path else None,
        "errors": errors,
        "error_count": len(errors),
        "elapsed_sec": round(time.monotonic() - started, 3),
    }
    return summary


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="T2 idempotent POSIX metadata backfill (dry-run default)."
    )
    parser.add_argument("--local-manifest", required=True)
    parser.add_argument("--bucket", default="luohy15")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--checkpoint", default=None)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--max-requests-per-second", type=float, default=0.0)
    parser.add_argument("--max-objects", type=int, default=None)
    parser.add_argument("--uid", type=int, default=1001)
    parser.add_argument("--gid", type=int, default=1001)
    parser.add_argument("--owner-key", default="file-owner")
    parser.add_argument("--group-key", default="file-group")
    parser.add_argument("--permissions-key", default="file-permissions")
    parser.add_argument("--dir-content-type", default="application/x-directory")
    parser.add_argument("--report", default=None)
    parser.add_argument("--profile", default=None)
    parser.add_argument("--region", default="us-east-1")
    parser.add_argument("--endpoint-url", default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.apply and args.dry_run:
        print("Refusing both --apply and --dry-run", file=sys.stderr)
        return 2
    dry_run = not args.apply
    entries = read_jsonl(Path(args.local_manifest))
    import boto3

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    client = session.client("s3", endpoint_url=args.endpoint_url)
    summary = run_backfill(
        client,
        bucket=args.bucket,
        entries=entries,
        uid=args.uid,
        gid=args.gid,
        keys={
            "owner": args.owner_key,
            "group": args.group_key,
            "permissions": args.permissions_key,
        },
        dry_run=dry_run,
        checkpoint_path=args.checkpoint,
        resume=args.resume,
        workers=max(1, args.workers),
        max_requests_per_second=args.max_requests_per_second,
        max_objects=args.max_objects,
        dir_content_type=args.dir_content_type,
    )
    if args.report:
        write_json(Path(args.report), summary)
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return 1 if summary["error_count"] else 0


if __name__ == "__main__":
    sys.exit(main())
