"""Owner-authenticated CDN->S3 URLs for workspace files (todo 5069).

Every file is served from its immutable ``files-v/`` object after the node's
current state proves the pointer is fresh (running node: fresh SSH stat with
small-file sha256; stopped node: matching pre-stop marker). A missing, stale,
deleted, denied or failed path returns null so the File viewer falls back to
the existing EC2 ``/read`` or ``/raw`` endpoint.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import os
import threading
import time
from typing import Any, Optional

from loguru import logger

from agent import file_mirror
from api.util import media_cdn

MAX_FILE_URL_PATHS = 50
STAT_TIMEOUT_SECONDS = 30
MIRROR_TIMEOUT_SECONDS = 300
DESCRIBE_TIMEOUT_SECONDS = 20

_S3_CLIENT = None
_S3_CLIENT_LOCK = threading.Lock()


def _workspace_home() -> str:
    raw = os.environ.get("Y_AGENT_HOME") or "/Users/roy/luohy15"
    return os.path.realpath(os.path.expanduser(raw))


WORKSPACE_HOME = _workspace_home()


def _s3_client():
    global _S3_CLIENT
    if _S3_CLIENT is None:
        with _S3_CLIENT_LOCK:
            if _S3_CLIENT is None:
                import boto3
                from botocore.config import Config

                _S3_CLIENT = boto3.client("s3", config=Config(signature_version="s3v4"))
    return _S3_CLIENT


def _resolve_vm_config(user_id: int, vm_name: Optional[str], work_dir: Optional[str]):
    from agent.config import resolve_vm_config

    return resolve_vm_config(user_id, vm_name, work_dir)


def _canonical_vm_name(vm_name: Optional[str]) -> str:
    from storage.service.vm_config import normalize_node_name

    return normalize_node_name(vm_name)


def _describe_instance(vm_config) -> tuple[str, Optional[datetime]]:
    from agent.ec2_wake import _ec2_client

    ec2 = _ec2_client(vm_config.ec2_region)
    response = ec2.describe_instances(InstanceIds=[vm_config.ec2_instance_id])
    reservations = response.get("Reservations") or []
    instances = reservations[0].get("Instances") if reservations else []
    if not instances:
        return "unknown", None
    instance = instances[0]
    state = str((instance.get("State") or {}).get("Name") or "unknown")
    transition = file_mirror.parse_state_transition_time(instance.get("StateTransitionReason"))
    return state, transition


def _stop_marker(vm_config) -> Optional[dict]:
    return file_mirror.get_file_stop_marker(vm_config.ec2_region, vm_config.ec2_instance_id)


def _signed_cloudfront_url(key: str) -> Optional[str]:
    return media_cdn.signed_cloudfront_url(key, log_context="file delivery")


def _make_runner(vm_config):
    return file_mirror.VmPoolRunner(vm_config)


def _is_within(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:
        return False


def _candidate_path(path: Any, work_dir: Optional[str], home: str) -> Optional[str]:
    """Resolve a request path the same way the File module /read route does.

    A path beginning with "/" or "~" ignores work_dir; "~" expansion and the
    authoritative workspace realpath check happen on the node. Tree-node
    absolute paths under the workspace are accepted directly.
    """
    if not isinstance(path, str) or not path or "\0" in path or "\\" in path:
        return None
    if path.startswith("/"):
        candidate = os.path.normpath(path)
        if not _is_within(candidate, home) or candidate == home:
            return None
        return candidate
    if path.startswith("~"):
        return path
    base = work_dir if work_dir else home
    if not isinstance(base, str) or not base or "\0" in base or not base.startswith("/") or base.startswith("~"):
        return None
    base_norm = os.path.normpath(base)
    if not _is_within(base_norm, home):
        return None
    candidate = os.path.normpath(os.path.join(base_norm, path))
    if not _is_within(candidate, home) or candidate == home:
        return None
    return candidate


def _sign_urls(s3, bucket: str, version_key: str) -> tuple[list[dict], float]:
    urls = []
    cdn_started = time.monotonic()
    cloudfront_url = _signed_cloudfront_url(version_key)
    cdn_ms = (time.monotonic() - cdn_started) * 1000.0
    if cloudfront_url:
        urls.append({"kind": "cloudfront", "url": cloudfront_url})
    try:
        s3_url = file_mirror.presign_get(s3, bucket, version_key)
    except Exception as exc:
        logger.warning("file delivery S3 presign failed key={}: {}", version_key, exc)
        s3_url = None
    if s3_url:
        urls.append({"kind": "s3", "url": s3_url})
    return urls, cdn_ms


def _log_timings(user_id: int, path_count: int, timings: dict[str, float]) -> None:
    logger.info(
        "file urls timing user_id={} paths={} state_ms={:.1f} stat_ms={:.1f} hash_ms={:.1f} "
        "pointer_ms={:.1f} mirror_ms={:.1f} sign_ms={:.1f} cdn_ms={:.1f}",
        user_id,
        path_count,
        timings["state"],
        timings["stat"],
        timings["hash"],
        timings["pointer"],
        timings["mirror"],
        timings["sign"],
        timings["cdn"],
    )


def _result_entry(pointer: dict, urls: list[dict]) -> dict:
    return {
        "content_key": pointer.get("content_key"),
        "size": pointer.get("size"),
        "content_type": pointer.get("content_type"),
        "urls": urls,
        "expires_in": file_mirror.URL_EXPIRES_IN,
    }


def _pointer_is_valid(pointer: Optional[dict], expected_hash: str) -> bool:
    if not isinstance(pointer, dict):
        return False
    if not isinstance(pointer.get("version_key"), str) or not pointer["version_key"]:
        return False
    if not isinstance(pointer.get("content_type"), str) or not isinstance(pointer.get("content_key"), str):
        return False
    if pointer.get("path_hash") != expected_hash:
        return False
    return True


def _stopped_results(
    *,
    user_id: int,
    vm_config,
    canonical_vm_name: str,
    candidates: list[str],
    bucket: str,
    s3,
    transition_time: Optional[datetime],
    timings: dict[str, float],
) -> dict[str, dict]:
    marker = _stop_marker(vm_config)
    if not file_mirror.stop_marker_matches(
        marker,
        instance_id=vm_config.ec2_instance_id,
        region=vm_config.ec2_region,
        transition_time=transition_time,
    ):
        logger.info(
            "file delivery stopped node marker mismatch instance={} region={}",
            vm_config.ec2_instance_id,
            vm_config.ec2_region,
        )
        return {}
    pointer_started = time.monotonic()

    stopped_candidates = [candidate for candidate in candidates if not candidate.startswith("~")]

    def load(candidate: str):
        ph = file_mirror.path_hash(canonical_vm_name, candidate)
        key = file_mirror.pointer_key(user_id, ph)
        try:
            pointer, _etag = file_mirror.get_pointer(s3, bucket, key)
        except Exception as exc:
            logger.warning("file delivery pointer read failed key={}: {}", key, exc)
            return candidate, ph, None
        return candidate, ph, pointer

    if stopped_candidates:
        with ThreadPoolExecutor(max_workers=min(8, len(stopped_candidates))) as pool:
            loaded = list(pool.map(load, stopped_candidates))
    else:
        loaded = []
    timings["pointer"] = (time.monotonic() - pointer_started) * 1000.0
    sign_started = time.monotonic()
    results = {}
    for candidate, ph, pointer in loaded:
        if not _pointer_is_valid(pointer, ph):
            continue
        urls, cdn_ms = _sign_urls(s3, bucket, pointer["version_key"])
        timings["cdn"] += cdn_ms
        if not urls:
            continue
        results[candidate] = _result_entry(pointer, urls)
    timings["sign"] = (time.monotonic() - sign_started) * 1000.0
    return results


def resolve_file_urls(
    user_id: int,
    paths: list[str],
    *,
    vm_name: Optional[str] = None,
    work_dir: Optional[str] = None,
) -> list[Optional[dict]]:
    """Resolve ordered CDN/S3 results for workspace file paths (null per failure)."""
    if not isinstance(paths, list):
        raise ValueError("paths must be a list")
    results: list[Optional[dict]] = [None] * len(paths)
    if not paths:
        return results
    home = os.path.realpath(os.path.expanduser(os.environ.get("Y_AGENT_HOME") or str(WORKSPACE_HOME)))
    candidate_by_input = [_candidate_path(path, work_dir, home) for path in paths]
    unique_candidates: list[str] = []
    for candidate in candidate_by_input:
        if candidate is not None and candidate not in unique_candidates:
            unique_candidates.append(candidate)
    if not unique_candidates:
        return results
    bucket = os.environ.get("Y_AGENT_S3_BUCKET", "").strip()
    if not bucket:
        return results
    timings = {"state": 0.0, "stat": 0.0, "hash": 0.0, "pointer": 0.0, "mirror": 0.0, "sign": 0.0, "cdn": 0.0}
    vm_config = _resolve_vm_config(user_id, vm_name, work_dir)
    canonical_vm_name = _canonical_vm_name(vm_name)
    use_ec2 = bool(vm_config.ec2_instance_id and vm_config.ec2_region and vm_config.api_token)
    fast_path = True
    transition_time: Optional[datetime] = None

    def map_results(by_candidate: dict[str, dict]) -> list[Optional[dict]]:
        mapped: list[Optional[dict]] = [None] * len(paths)
        for index, candidate in enumerate(candidate_by_input):
            if candidate is not None and candidate in by_candidate:
                mapped[index] = by_candidate[candidate]
        return mapped

    state_started = time.monotonic()
    if use_ec2:
        from agent.ec2_wake import _is_stale

        fast_path = not _is_stale(vm_config.last_up)
        if not fast_path:
            try:
                state, transition_time = _describe_instance(vm_config)
            except Exception as exc:
                logger.warning("file delivery describe failed instance={}: {}", vm_config.ec2_instance_id, exc)
                timings["state"] = (time.monotonic() - state_started) * 1000.0
                _log_timings(user_id, len(paths), timings)
                return results
            if state == "stopped":
                timings["state"] = (time.monotonic() - state_started) * 1000.0
                stopped = _stopped_results(
                    user_id=user_id,
                    vm_config=vm_config,
                    canonical_vm_name=canonical_vm_name,
                    candidates=unique_candidates,
                    bucket=bucket,
                    s3=_s3_client(),
                    transition_time=transition_time,
                    timings=timings,
                )
                _log_timings(user_id, len(paths), timings)
                return map_results(stopped)
            if state != "running":
                timings["state"] = (time.monotonic() - state_started) * 1000.0
                _log_timings(user_id, len(paths), timings)
                return results
    timings["state"] = (time.monotonic() - state_started) * 1000.0

    s3 = _s3_client()
    runner = _make_runner(vm_config)
    try:
        stat_started = time.monotonic()
        try:
            stat_response = file_mirror.stat_paths(
                runner,
                unique_candidates,
                home,
                timeout=STAT_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            logger.warning("file delivery stat failed user_id={}: {}", user_id, exc)
            timings["stat"] = (time.monotonic() - stat_started) * 1000.0
            if use_ec2 and fast_path:
                try:
                    state, transition_time = _describe_instance(vm_config)
                except Exception as describe_exc:
                    logger.warning("file delivery stat-failure describe failed: {}", describe_exc)
                    state = "unknown"
                if state == "stopped":
                    timings["state"] += (time.monotonic() - stat_started) * 1000.0
                    stopped = _stopped_results(
                        user_id=user_id,
                        vm_config=vm_config,
                        canonical_vm_name=canonical_vm_name,
                        candidates=unique_candidates,
                        bucket=bucket,
                        s3=s3,
                        transition_time=transition_time,
                        timings=timings,
                    )
                    _log_timings(user_id, len(paths), timings)
                    return map_results(stopped)
            _log_timings(user_id, len(paths), timings)
            return results
        timings["stat"] = (time.monotonic() - stat_started) * 1000.0
        timings["hash"] = float(stat_response.get("hash_ms") or 0.0)
        stat_results = stat_response.get("results")
        if not isinstance(stat_results, list) or len(stat_results) != len(unique_candidates):
            logger.warning("file delivery stat result shape mismatch expected={}", len(unique_candidates))
            _log_timings(user_id, len(paths), timings)
            return results

        pointer_candidates: list[tuple[str, str, dict]] = []
        cleanup_paths: list[str] = []
        for candidate, entry in zip(unique_candidates, stat_results, strict=True):
            if not isinstance(entry, dict):
                continue
            status = entry.get("status")
            resolved = entry.get("resolved_path") or candidate
            if status == "ok":
                pointer_candidates.append((candidate, resolved, entry))
            elif status in ("missing", "denied", "dir"):
                cleanup_paths.append(resolved)
        for resolved in cleanup_paths:
            ph = file_mirror.path_hash(canonical_vm_name, resolved)
            try:
                file_mirror.delete_pointer_key(s3, bucket, file_mirror.pointer_key(user_id, ph))
            except Exception as exc:
                logger.warning("file delivery pointer cleanup failed path={}: {}", resolved, exc)

        pointer_started = time.monotonic()
        pointer_map: dict[str, tuple[Optional[dict], Optional[str]]] = {}
        pointer_errors: set[str] = set()

        def load_pointer(resolved: str):
            ph = file_mirror.path_hash(canonical_vm_name, resolved)
            key = file_mirror.pointer_key(user_id, ph)
            try:
                return resolved, file_mirror.get_pointer(s3, bucket, key)
            except Exception as exc:
                logger.warning("file delivery pointer read failed key={}: {}", key, exc)
                return resolved, None

        if pointer_candidates:
            with ThreadPoolExecutor(max_workers=min(8, len(pointer_candidates))) as pool:
                for resolved, pair in pool.map(load_pointer, [item[1] for item in pointer_candidates]):
                    if pair is None:
                        pointer_errors.add(resolved)
                    else:
                        pointer_map[resolved] = pair
        timings["pointer"] = (time.monotonic() - pointer_started) * 1000.0

        dirty_items = []
        ready_versions: dict[str, tuple[dict, Optional[str]]] = {}
        for _candidate, resolved, entry in pointer_candidates:
            if resolved in pointer_errors:
                continue
            pointer, etag = pointer_map.get(resolved, (None, None))
            snapshot = {"stat": entry.get("stat"), "sha256": entry.get("sha256")}
            expected_hash = file_mirror.path_hash(canonical_vm_name, resolved)
            if pointer is not None and file_mirror.pointer_matches_snapshot(
                pointer, snapshot, expected_hash
            ):
                ready_versions[resolved] = (pointer, None)
            else:
                dirty_items.append(
                    {
                        "resolved_path": resolved,
                        "content_key": entry.get("content_key"),
                        "stat": entry.get("stat"),
                        "sha256": entry.get("sha256"),
                        "old_etag": etag,
                    }
                )
        if dirty_items:
            mirror_started = time.monotonic()
            mirror_results = file_mirror.upload_mirror_items(
                runner,
                s3,
                bucket,
                owner_id=user_id,
                vm_name=canonical_vm_name,
                items=dirty_items,
                timeout=MIRROR_TIMEOUT_SECONDS,
            )
            timings["mirror"] = (time.monotonic() - mirror_started) * 1000.0
            for item in dirty_items:
                resolved = item["resolved_path"]
                result = mirror_results.get(resolved)
                if result and result.get("ok"):
                    ready_versions[resolved] = (result["pointer"], result["version_key"])
                else:
                    logger.warning(
                        "file delivery mirror failed path={} error={}",
                        resolved,
                        (result or {}).get("error"),
                    )

        sign_started = time.monotonic()
        signed_by_resolved: dict[str, dict] = {}
        for resolved, (pointer, fresh_version) in ready_versions.items():
            version = fresh_version or pointer.get("version_key")
            if not isinstance(version, str) or not version:
                continue
            urls, cdn_ms = _sign_urls(s3, bucket, version)
            timings["cdn"] += cdn_ms
            if not urls:
                continue
            signed_by_resolved[resolved] = _result_entry(pointer, urls)
        timings["sign"] = (time.monotonic() - sign_started) * 1000.0
        by_candidate = {}
        for candidate, resolved, _entry in pointer_candidates:
            if resolved in signed_by_resolved:
                by_candidate[candidate] = signed_by_resolved[resolved]
        _log_timings(user_id, len(paths), timings)
        return map_results(by_candidate)
    finally:
        try:
            runner.close()
        except Exception as exc:
            logger.warning("file delivery runner close failed: {}", exc)
