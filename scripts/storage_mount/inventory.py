"""T1: local/bucket inventory and read-only reconcile dry-run for todo 5069.

Read-only by construction: this module only lists and heads S3 objects and never
issues PutObject / CopyObject / DeleteObject calls.  Use the offline
``--bucket-manifest`` path for deterministic checks without AWS credentials.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import posixpath
import stat
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from .common import iso_ns, now_iso, parse_iso_seconds, read_jsonl, write_json, write_jsonl
from .rules import classify_path, is_bindable_category, normalize_rel

ROOT = Path("/Users/roy/luohy15")


def _file_hashes(path: Path) -> tuple[str, str]:
    md5 = hashlib.md5()
    sha256 = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            md5.update(chunk)
            sha256.update(chunk)
    return md5.hexdigest(), sha256.hexdigest()


def scan_local_tree(
    local_root: str | Path,
    *,
    hash_mode: str = "small",
    hash_max_bytes: int = 1_048_576,
) -> dict[str, Any]:
    """Scan included local entries and bind candidates (no symlink following)."""
    root = Path(local_root)
    if not root.is_dir():
        raise SystemExit(f"local root is not a directory: {root}")

    entries: list[dict[str, Any]] = []
    bind_entries: list[dict[str, Any]] = []
    local_categories: Counter[str] = Counter()
    permission_distribution: Counter[str] = Counter()
    uid_gid_distribution: Counter[str] = Counter()
    included_bytes = 0
    bind_bytes = 0

    def walk(abs_dir: Path, rel_dir: str) -> None:
        nonlocal included_bytes, bind_bytes
        with os.scandir(abs_dir) as iterator:
            children = sorted(iterator, key=lambda item: item.name)
        for child in children:
            rel = posixpath.join(rel_dir, child.name) if rel_dir else child.name
            try:
                st = child.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(st.st_mode):
                kind = "symlink"
                is_dir = False
            elif stat.S_ISDIR(st.st_mode):
                kind = "dir"
                is_dir = True
            elif stat.S_ISREG(st.st_mode):
                kind = "file"
                is_dir = False
            elif stat.S_ISSOCK(st.st_mode):
                kind = "socket"
                is_dir = False
            else:
                kind = "other"
                is_dir = False
            category = classify_path(rel, is_dir=is_dir)
            local_categories[category] += 1

            if category == "included":
                mode = f"{stat.S_IMODE(st.st_mode):04o}"
                mode_bits = f"{st.st_mode:07o}"
                entry: dict[str, Any] = {
                    "path": rel,
                    "type": kind,
                    "category": category,
                    "size": st.st_size if kind in ("file", "symlink") else 0,
                    "mtime_ns": st.st_mtime_ns,
                    "mtime": iso_ns(st.st_mtime_ns),
                    "mode": mode,
                    "mode_bits": mode_bits,
                    "uid": st.st_uid,
                    "gid": st.st_gid,
                }
                if kind == "symlink":
                    entry["link_target"] = os.readlink(child.path)
                elif kind == "file":
                    compute = hash_mode == "all" or (
                        hash_mode == "small" and st.st_size <= hash_max_bytes
                    )
                    if compute:
                        md5, sha256 = _file_hashes(Path(child.path))
                        entry["md5"] = md5
                        entry["sha256"] = sha256
                    else:
                        entry["md5"] = None
                        entry["sha256"] = None
                entries.append(entry)
                if kind in ("file", "dir"):
                    permission_distribution[mode] += 1
                    uid_gid_distribution[f"{st.st_uid}:{st.st_gid}"] += 1
                if kind == "file":
                    included_bytes += st.st_size
                if kind == "dir":
                    walk(Path(child.path), rel)
            elif is_bindable_category(category):
                bind_entries.append(
                    {
                        "path": rel,
                        "type": kind,
                        "category": category,
                        "size": st.st_size if kind in ("file", "symlink") else 0,
                        "mode": f"{stat.S_IMODE(st.st_mode):04o}",
                    }
                )
                if kind == "file":
                    bind_bytes += st.st_size

    walk(root, "")
    entries.sort(key=lambda item: item["path"])
    bind_entries.sort(key=lambda item: item["path"])
    counts = Counter(entry["type"] for entry in entries)
    return {
        "entries": entries,
        "bind_entries": bind_entries,
        "stats": {
            "local_root": str(root),
            "local_entries": len(entries),
            "local_files": counts.get("file", 0),
            "local_dirs": counts.get("dir", 0),
            "local_symlinks": counts.get("symlink", 0),
            "local_sockets": counts.get("socket", 0),
            "local_included_bytes": included_bytes,
            "bind_candidates": len(bind_entries),
            "bind_candidates_bytes": bind_bytes,
            "bind_categories": dict(sorted(Counter(item["category"] for item in bind_entries).items())),
            "local_categories": dict(sorted(local_categories.items())),
            "permission_distribution": dict(sorted(permission_distribution.items())),
            "uid_gid_distribution": dict(sorted(uid_gid_distribution.items())),
        },
    }


def _is_not_found(exc: Exception) -> bool:
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return False
    code = str(response.get("Error", {}).get("Code", ""))
    return code in {"404", "NoSuchKey", "NotFound"}


def list_bucket(
    client: Any,
    bucket: str,
    *,
    head_metadata: bool = False,
) -> list[dict[str, Any]]:
    """List bucket keys (read-only), classifying every object and directory marker."""
    entries: list[dict[str, Any]] = []
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            marker = key.endswith("/")
            rel = key.rstrip("/")
            if not rel:
                continue
            category = classify_path(rel, is_dir=marker)
            entry: dict[str, Any] = {
                "key": key,
                "path": rel,
                "marker": marker,
                "category": category,
                "size": int(obj.get("Size", 0)),
                "etag": str(obj.get("ETag", "")).strip('"'),
                "version_id": obj.get("VersionId"),
                "last_modified": (
                    obj["LastModified"].isoformat()
                    if hasattr(obj.get("LastModified"), "isoformat")
                    else obj.get("LastModified")
                ),
                "metadata": None,
                "content_type": None,
                "content_disposition": None,
                "cache_control": None,
            }
            if head_metadata and category == "included":
                try:
                    head = client.head_object(Bucket=bucket, Key=key)
                except Exception as exc:  # read-only head; skip vanished object
                    if _is_not_found(exc):
                        continue
                    raise
                entry["metadata"] = head.get("Metadata") or {}
                entry["content_type"] = head.get("ContentType")
                entry["content_disposition"] = head.get("ContentDisposition")
                entry["cache_control"] = head.get("CacheControl")
                if head.get("VersionId"):
                    entry["version_id"] = head.get("VersionId")
                if head.get("ETag"):
                    entry["etag"] = str(head.get("ETag")).strip('"')
            entries.append(entry)
    entries.sort(key=lambda item: item["key"])
    return entries


def load_bucket_manifest(path: str | Path) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for raw in read_jsonl(Path(path)):
        key = raw.get("key") or (
            normalize_rel(raw["path"]) + ("/" if raw.get("marker") else "")
        )
        marker = bool(raw.get("marker", key.endswith("/")))
        rel = normalize_rel(key.rstrip("/"))
        entry = dict(raw)
        entry["key"] = key
        entry["path"] = rel
        entry["marker"] = marker
        entry["category"] = classify_path(rel, is_dir=marker)
        entry.setdefault("size", 0)
        entry.setdefault("etag", "")
        entry.setdefault("version_id", None)
        entry.setdefault("last_modified", None)
        entry.setdefault("metadata", None)
        entries.append(entry)
    entries.sort(key=lambda item: item["key"])
    return entries


def _bucket_mtime_seconds(entry: dict[str, Any]) -> float | None:
    metadata = entry.get("metadata") or {}
    for key in ("mtime", "Mtime"):
        if isinstance(metadata, dict) and metadata.get(key) is not None:
            parsed = parse_iso_seconds(metadata[key])
            if parsed is not None:
                return parsed
    parsed = parse_iso_seconds(entry.get("last_modified"))
    return parsed


def _entry_brief(entry: dict[str, Any], *, local: bool) -> dict[str, Any]:
    if local:
        return {
            "type": entry.get("type"),
            "size": entry.get("size"),
            "mtime_ns": entry.get("mtime_ns"),
            "mode": entry.get("mode"),
            "uid": entry.get("uid"),
            "gid": entry.get("gid"),
            "md5": entry.get("md5"),
            "sha256": entry.get("sha256"),
        }
    return {
        "key": entry.get("key"),
        "marker": entry.get("marker"),
        "size": entry.get("size"),
        "etag": entry.get("etag"),
        "version_id": entry.get("version_id"),
        "last_modified": entry.get("last_modified"),
        "metadata": entry.get("metadata"),
    }


def reconcile(
    local_entries: list[dict[str, Any]],
    bucket_entries: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compare local included entries with bucket included objects/markers."""
    bucket_files: dict[str, dict[str, Any]] = {}
    bucket_markers: dict[str, dict[str, Any]] = {}
    bucket_categories: dict[str, dict[str, int]] = {}
    for entry in bucket_entries:
        category = entry.get("category") or classify_path(
            entry["path"], is_dir=bool(entry.get("marker"))
        )
        bucket_categories.setdefault(category, {"objects": 0, "markers": 0, "bytes": 0})
        if entry.get("marker"):
            bucket_categories[category]["markers"] += 1
            if category == "included":
                bucket_markers[entry["path"]] = entry
        else:
            bucket_categories[category]["objects"] += 1
            bucket_categories[category]["bytes"] += int(entry.get("size") or 0)
            if category == "included":
                bucket_files[entry["path"]] = entry

    diffs: list[dict[str, Any]] = []
    kinds: Counter[str] = Counter()
    bytes_by_kind: Counter[str] = Counter()
    local_files: dict[str, dict[str, Any]] = {}
    local_dirs: dict[str, dict[str, Any]] = {}
    for entry in local_entries:
        kind = entry.get("type")
        if kind == "dir":
            local_dirs[entry["path"]] = entry
        elif kind == "file":
            local_files[entry["path"]] = entry

    ok_files = 0
    ok_markers = 0
    for entry in sorted(local_entries, key=lambda item: item["path"]):
        path = entry["path"]
        kind = entry.get("type")
        if kind == "dir":
            if path in bucket_markers:
                ok_markers += 1
                continue
            kinds["missing_marker"] += 1
            diffs.append(
                {
                    "path": path,
                    "kind": "missing_marker",
                    "category": "included",
                    "reason": "marker_missing",
                    "local": _entry_brief(entry, local=True),
                    "bucket": None,
                }
            )
            continue
        if kind == "symlink":
            kinds["symlink_pending"] += 1
            diffs.append(
                {
                    "path": path,
                    "kind": "symlink_pending",
                    "category": "included",
                    "reason": "symlink_representation_pending_pilot",
                    "local": _entry_brief(entry, local=True),
                    "bucket": _entry_brief(bucket_files[path], local=False)
                    if path in bucket_files
                    else None,
                }
            )
            continue
        if kind != "file":
            kinds["unsupported_local"] += 1
            diffs.append(
                {
                    "path": path,
                    "kind": "unsupported_local",
                    "category": "included",
                    "reason": f"local_{kind}",
                    "local": _entry_brief(entry, local=True),
                    "bucket": None,
                }
            )
            continue
        bucket_entry = bucket_files.get(path)
        if bucket_entry is None:
            kinds["missing"] += 1
            bytes_by_kind["missing"] += int(entry.get("size") or 0)
            diffs.append(
                {
                    "path": path,
                    "kind": "missing",
                    "category": "included",
                    "reason": "bucket_missing",
                    "local": _entry_brief(entry, local=True),
                    "bucket": None,
                }
            )
            continue
        reasons: list[str] = []
        if int(entry.get("size") or 0) != int(bucket_entry.get("size") or 0):
            reasons.append("size")
        local_md5 = entry.get("md5")
        bucket_etag = str(bucket_entry.get("etag") or "").lower()
        if (
            local_md5
            and len(bucket_etag) == 32
            and all(ch in "0123456789abcdef" for ch in bucket_etag)
            and local_md5 != bucket_etag
        ):
            reasons.append("md5")
        if not reasons:
            local_sec = int(entry.get("mtime_ns") or 0) // 1_000_000_000
            bucket_sec = _bucket_mtime_seconds(bucket_entry)
            if bucket_sec is not None and abs(local_sec - bucket_sec) > 1.0:
                reasons.append("mtime")
        if reasons:
            kinds["changed"] += 1
            bytes_by_kind["changed"] += int(entry.get("size") or 0)
            diffs.append(
                {
                    "path": path,
                    "kind": "changed",
                    "category": "included",
                    "reason": ",".join(reasons),
                    "local": _entry_brief(entry, local=True),
                    "bucket": _entry_brief(bucket_entry, local=False),
                }
            )
        else:
            ok_files += 1

    for path, bucket_entry in sorted(bucket_files.items()):
        local_entry = local_files.get(path)
        if local_entry is not None:
            continue
        if path in local_dirs:
            reason = "type_conflict_local_dir"
        else:
            reason = "bucket_only"
        kinds["stale"] += 1
        bytes_by_kind["stale"] += int(bucket_entry.get("size") or 0)
        diffs.append(
            {
                "path": path,
                "kind": "stale",
                "category": "included",
                "reason": reason,
                "local": None,
                "bucket": _entry_brief(bucket_entry, local=False),
            }
        )

    for path, bucket_entry in sorted(bucket_markers.items()):
        if path in local_dirs:
            continue
        kinds["stale_marker"] += 1
        diffs.append(
            {
                "path": path,
                "kind": "stale_marker",
                "category": "included",
                "reason": "bucket_only_marker",
                "local": None,
                "bucket": _entry_brief(bucket_entry, local=False),
            }
        )

    samples: dict[str, list[str]] = {}
    for diff in diffs:
        bucket = samples.setdefault(diff["kind"], [])
        if len(bucket) < 5:
            bucket.append(diff["path"])

    return {
        "diffs": diffs,
        "summary": {
            "bucket_categories": bucket_categories,
            "bucket_included_objects": len(bucket_files),
            "bucket_included_markers": len(bucket_markers),
            "ok_files": ok_files,
            "ok_markers": ok_markers,
            "diffs": dict(sorted(kinds.items())),
            "diff_bytes": dict(sorted(bytes_by_kind.items())),
            "samples": samples,
            "write_requests": 0,
        },
    }


def run_inventory(
    *,
    local_root: str | Path,
    bucket: str,
    out_dir: str | Path,
    bucket_entries: list[dict[str, Any]] | None = None,
    hash_mode: str = "small",
    hash_max_bytes: int = 1_048_576,
    bucket_source: str = "manifest",
) -> dict[str, Any]:
    scan = scan_local_tree(local_root, hash_mode=hash_mode, hash_max_bytes=hash_max_bytes)
    if bucket_entries is None:
        bucket_entries = []
    comparison = reconcile(scan["entries"], bucket_entries)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    local_manifest = out / "local-manifest.jsonl"
    bucket_manifest = out / "bucket-manifest.jsonl"
    diff_manifest = out / "reconcile-diff.jsonl"
    bind_candidates = out / "bind-candidates.jsonl"
    report_path = out / "reconcile-report.json"
    write_jsonl(local_manifest, scan["entries"])
    write_jsonl(bucket_manifest, bucket_entries)
    write_jsonl(diff_manifest, comparison["diffs"])
    write_jsonl(bind_candidates, scan["bind_entries"])
    bucket_counts = Counter(entry.get("category") for entry in bucket_entries)
    report: dict[str, Any] = {
        "generated_at": now_iso(),
        "tool": "scripts.storage_mount.inventory",
        "dry_run": True,
        "write_requests": 0,
        "bucket": bucket,
        "bucket_source": bucket_source,
        "hash_mode": hash_mode,
        "hash_max_bytes": hash_max_bytes,
        "counts": {
            "local_entries": scan["stats"]["local_entries"],
            "local_files": scan["stats"]["local_files"],
            "local_dirs": scan["stats"]["local_dirs"],
            "local_symlinks": scan["stats"]["local_symlinks"],
            "local_sockets": scan["stats"]["local_sockets"],
            "local_included_bytes": scan["stats"]["local_included_bytes"],
            "bind_candidates": scan["stats"]["bind_candidates"],
            "bind_candidates_bytes": scan["stats"]["bind_candidates_bytes"],
            "bucket_entries": len(bucket_entries),
            "bucket_objects": sum(1 for entry in bucket_entries if not entry.get("marker")),
            "bucket_markers": sum(1 for entry in bucket_entries if entry.get("marker")),
            "bucket_categories": dict(sorted(bucket_counts.items())),
        },
        "local_categories": scan["stats"]["local_categories"],
        "bind_categories": scan["stats"]["bind_categories"],
        "permission_distribution": scan["stats"]["permission_distribution"],
        "uid_gid_distribution": scan["stats"]["uid_gid_distribution"],
        "reconcile": comparison["summary"],
        "artifacts": {
            "local_manifest": str(local_manifest),
            "bucket_manifest": str(bucket_manifest),
            "diff_manifest": str(diff_manifest),
            "bind_candidates": str(bind_candidates),
            "report": str(report_path),
        },
    }
    write_json(report_path, report)
    return report


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="T1 local/bucket inventory and reconcile dry-run (read-only)."
    )
    parser.add_argument("--local-root", default=str(ROOT))
    parser.add_argument("--bucket", default="luohy15")
    parser.add_argument(
        "--bucket-manifest",
        help="offline bucket JSONL manifest; avoids AWS entirely",
    )
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--hash-mode", choices=("all", "small", "none"), default="small")
    parser.add_argument("--hash-max-bytes", type=int, default=1_048_576)
    parser.add_argument(
        "--head-metadata",
        action="store_true",
        help="head included objects to collect metadata/version details (read-only)",
    )
    parser.add_argument("--profile", default=None)
    parser.add_argument("--region", default="us-east-1")
    parser.add_argument("--endpoint-url", default=None)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="accepted for the plan command; this tool never writes AWS",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.bucket_manifest:
        bucket_entries = load_bucket_manifest(args.bucket_manifest)
        bucket_source = f"manifest:{args.bucket_manifest}"
    else:
        import boto3

        session = boto3.Session(profile_name=args.profile, region_name=args.region)
        client = session.client("s3", endpoint_url=args.endpoint_url)
        bucket_entries = list_bucket(
            client, args.bucket, head_metadata=args.head_metadata
        )
        bucket_source = "s3-list-objects-v2"
    report = run_inventory(
        local_root=args.local_root,
        bucket=args.bucket,
        out_dir=args.out_dir,
        bucket_entries=bucket_entries,
        hash_mode=args.hash_mode,
        hash_max_bytes=args.hash_max_bytes,
        bucket_source=bucket_source,
    )
    print(json.dumps(report["reconcile"], ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
