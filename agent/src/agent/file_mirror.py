"""Versioned S3 file delivery mirror shared by the API and idle-stop (todo 5069).

Delivery serves immutable ``files-v/`` objects referenced by an owner/path
pointer JSON under ``files-p/``. A running node is validated with a fresh EC2
stat (plus sha256 for small files); idle-stop catches every changed mirrored
file up to S3 before stopping and writes a stop marker bound to the EC2 stop
transition so a stopped node can trust pointers without SSH.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import mimetypes
import os
import re
import threading
import time
from typing import Any, Optional
from urllib.parse import quote
from uuid import uuid4

from loguru import logger


VERSION_PREFIX = "files-v/"
POINTER_PREFIX = "files-p/"
SMALL_FILE_MAX_BYTES = 256 * 1024
SMALL_HASH_BATCH_MAX_BYTES = 2 * 1024 * 1024
URL_EXPIRES_IN = 3600
MIRROR_ROOTS = ("pages", "journals", "notes")
STATE_DIR_ENV = "Y_AGENT_FILE_MIRROR_STATE_DIR"
DEFAULT_STATE_DIR = "~/.local/state/y-agent/file-mirror"
PRE_STOP_TIMEOUT_SECONDS = 120
UPLOAD_TIMEOUT_SECONDS = 300
UPLOAD_BATCH_FILES = 32
UPLOAD_BATCH_BYTES = 8 * 1024 * 1024
BACKFILL_TIMEOUT_SECONDS = 840
UPLOAD_CONCURRENCY = 8
STOP_MARKER_NAME = "file_mirror_stop"
FSTAT_FIELDS = ("size", "mtime_ns", "ctime_ns", "inode", "mode", "uid", "gid", "nlink")

_S3_CLIENT = None
_S3_CLIENT_LOCK = threading.Lock()


class MirrorScriptError(RuntimeError):
    """A node-side mirror script failed, timed out or returned invalid JSON."""


class MirrorCatchUpError(RuntimeError):
    """Pre-stop mirror catch-up did not complete; hibernation must not proceed."""


def default_workspace_home() -> str:
    return os.path.expanduser(os.environ.get("Y_AGENT_HOME") or "/Users/roy/luohy15")


def default_state_dir() -> str:
    # Kept unexpanded: the node-side script expands "~" with the node's HOME.
    return os.environ.get(STATE_DIR_ENV) or DEFAULT_STATE_DIR


def path_hash(vm_name: str, resolved_path: str) -> str:
    return hashlib.sha256(f"{vm_name}\0{resolved_path}".encode("utf-8")).hexdigest()


def pointer_key(owner_id: int, path_hash_value: str) -> str:
    return f"{POINTER_PREFIX}{int(owner_id)}/{path_hash_value}.json"


def version_key(owner_id: int, path_hash_value: str) -> str:
    return f"{VERSION_PREFIX}{int(owner_id)}/{path_hash_value}/{uuid4().hex}"


def content_type_for(path: str) -> str:
    guessed = mimetypes.guess_type(path)[0]
    return guessed or "application/octet-stream"


def content_disposition_for(path: str) -> str:
    filename = os.path.basename(path) or "file"
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", filename).strip("_") or "file"
    encoded = quote(filename, safe="")
    if encoded != filename:
        return f"attachment; filename=\"{safe}\"; filename*=UTF-8''{encoded}"
    return f"attachment; filename=\"{safe}\""


def parse_state_transition_time(reason: Optional[str]) -> Optional[datetime]:
    match = re.search(r"\((\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) GMT\)", reason or "")
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _iso_seconds(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _stop_action(region: str, instance_id: str) -> str:
    return f"node-idle-stop:{region}:{instance_id}"


def write_file_stop_marker(region: str, instance_id: str) -> dict:
    """Write the pre-stop marker after catch-up succeeds, before stop_instances."""
    from storage.repository import pipeline_lock

    marker = {
        "instance_id": instance_id,
        "region": region,
        "token": uuid4().hex,
        "requested_at": _iso_seconds(datetime.now(timezone.utc)),
        "stopped_at": None,
    }
    pipeline_lock.set_marker_text(_stop_action(region, instance_id), STOP_MARKER_NAME, json.dumps(marker))
    return marker


def record_file_stop_stopped(region: str, instance_id: str, transition_time: datetime) -> Optional[dict]:
    """Bind the marker to EC2's observed stop transition time."""
    marker = get_file_stop_marker(region, instance_id)
    if marker is None:
        return None
    marker["stopped_at"] = _iso_seconds(transition_time)
    from storage.repository import pipeline_lock

    pipeline_lock.set_marker_text(_stop_action(region, instance_id), STOP_MARKER_NAME, json.dumps(marker))
    return marker


def clear_file_stop_marker(region: str, instance_id: str) -> None:
    from storage.repository import pipeline_lock

    pipeline_lock.delete_marker(_stop_action(region, instance_id), STOP_MARKER_NAME)


def get_file_stop_marker(region: str, instance_id: str) -> Optional[dict]:
    from storage.repository import pipeline_lock

    raw = pipeline_lock.get_marker_text(_stop_action(region, instance_id), STOP_MARKER_NAME)
    if not raw:
        return None
    try:
        marker = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return marker if isinstance(marker, dict) else None


def stop_marker_matches(
    marker: Optional[dict],
    *,
    instance_id: str,
    region: str,
    transition_time: Optional[datetime],
) -> bool:
    if not isinstance(marker, dict):
        return False
    if marker.get("instance_id") != instance_id or marker.get("region") != region:
        return False
    if not marker.get("token"):
        return False
    stopped_at = marker.get("stopped_at")
    if not isinstance(stopped_at, str) or transition_time is None:
        return False
    return stopped_at == _iso_seconds(transition_time)


def invalidate_file_stop_marker(region: str, instance_id: str) -> None:
    """Wake invalidates the stop marker; a later external stop must not inherit it."""
    if not region or not instance_id:
        return
    clear_file_stop_marker(region, instance_id)


def s3_client():
    global _S3_CLIENT
    if _S3_CLIENT is None:
        with _S3_CLIENT_LOCK:
            if _S3_CLIENT is None:
                import boto3
                from botocore.config import Config

                _S3_CLIENT = boto3.client("s3", config=Config(signature_version="s3v4"))
    return _S3_CLIENT


def _s3_error_code(exc) -> str:
    from botocore.exceptions import ClientError

    if isinstance(exc, ClientError):
        return str(exc.response.get("Error", {}).get("Code", ""))
    return ""


def _body_bytes(response: dict) -> bytes:
    body = response.get("Body")
    if body is None:
        return b""
    if hasattr(body, "read"):
        return body.read()
    return bytes(body)


def get_pointer(s3, bucket: str, key: str) -> tuple[Optional[dict], Optional[str]]:
    try:
        response = s3.get_object(Bucket=bucket, Key=key)
    except Exception as exc:
        if _s3_error_code(exc) in {"NoSuchKey", "404", "NotFound"}:
            return None, None
        raise
    etag = response.get("ETag")
    etag = str(etag) if etag is not None else None
    try:
        pointer = json.loads(_body_bytes(response).decode("utf-8"))
    except Exception:
        pointer = {}
    if not isinstance(pointer, dict):
        pointer = {}
    return pointer, etag


def put_pointer_cas(s3, bucket: str, key: str, pointer: dict, *, old_etag: Optional[str]) -> bool:
    kwargs = {
        "Bucket": bucket,
        "Key": key,
        "Body": json.dumps(pointer, sort_keys=True).encode("utf-8"),
        "ContentType": "application/json",
    }
    if old_etag:
        kwargs["IfMatch"] = old_etag
    else:
        kwargs["IfNoneMatch"] = "*"
    try:
        s3.put_object(**kwargs)
        return True
    except Exception as exc:
        if _s3_error_code(exc) in {"PreconditionFailed", "412"}:
            return False
        raise


def delete_pointer_key(s3, bucket: str, key: str) -> None:
    try:
        s3.delete_object(Bucket=bucket, Key=key)
    except Exception as exc:
        if _s3_error_code(exc) in {"NoSuchKey", "404", "NotFound"}:
            return
        raise


def presign_put(s3, bucket: str, key: str, content_type: str, content_disposition: str) -> str:
    return s3.generate_presigned_url(
        "put_object",
        Params={
            "Bucket": bucket,
            "Key": key,
            "ContentType": content_type,
            "ContentDisposition": content_disposition,
            "IfNoneMatch": "*",
        },
        ExpiresIn=URL_EXPIRES_IN,
    )


def presign_get(s3, bucket: str, key: str) -> str:
    return s3.generate_presigned_url(
        "get_object",
        Params={"Bucket": bucket, "Key": key},
        ExpiresIn=URL_EXPIRES_IN,
    )


def list_owner_pointers(s3, bucket: str, workspace_home: str, owner_id: int) -> dict[str, dict]:
    prefix = f"{POINTER_PREFIX}{int(owner_id)}/"
    keys = []
    kwargs = {"Bucket": bucket, "Prefix": prefix}
    while True:
        response = s3.list_objects_v2(**kwargs)
        for item in response.get("Contents", []) or []:
            keys.append(item["Key"])
        if not response.get("IsTruncated"):
            break
        kwargs["ContinuationToken"] = response.get("NextContinuationToken")
    if not keys:
        return {}

    def load(key):
        pointer, etag = get_pointer(s3, bucket, key)
        return key, pointer, etag

    with ThreadPoolExecutor(max_workers=min(16, len(keys))) as pool:
        loaded = list(pool.map(load, keys))
    home_real = os.path.realpath(os.path.expanduser(workspace_home))
    pointers = {}
    for key, pointer, etag in loaded:
        if not pointer:
            continue
        content_key = pointer.get("content_key")
        if not isinstance(content_key, str) or not content_key or content_key.startswith("/"):
            continue
        resolved = os.path.normpath(os.path.join(home_real, content_key))
        pointers[resolved] = {"pointer": pointer, "pointer_key": key, "etag": etag}
    return pointers


def pointer_matches_snapshot(
    pointer: Optional[dict], snapshot: dict, expected_path_hash: Optional[str] = None
) -> bool:
    if not isinstance(pointer, dict) or not isinstance(pointer.get("version_key"), str):
        return False
    if not isinstance(pointer.get("content_type"), str) or not isinstance(pointer.get("content_key"), str):
        return False
    if expected_path_hash is not None and pointer.get("path_hash") != expected_path_hash:
        return False
    stat = snapshot.get("stat") or {}
    for field in FSTAT_FIELDS:
        if pointer.get(field) != stat.get(field):
            return False
    probe_sha = snapshot.get("sha256")
    if probe_sha is not None:
        return pointer.get("sha256") == probe_sha
    return True


def parse_script_output(text: str) -> dict:
    text = str(text or "").strip()
    if not text:
        raise MirrorScriptError("empty node script output")
    try:
        result = json.loads(text)
    except json.JSONDecodeError as exc:
        raise MirrorScriptError(f"invalid node script output: {exc}") from exc
    if not isinstance(result, dict):
        raise MirrorScriptError("node script output is not an object")
    return result


def run_node_script(runner, script: str, payload: dict, timeout: float) -> dict:
    result = runner(script, payload, timeout)
    if isinstance(result, dict):
        return result
    return parse_script_output(result)


class VmPoolRunner:
    """Run node scripts through the shared VM command path."""

    def __init__(self, vm_config, *, wake: bool | str = False):
        self.vm_config = vm_config
        self.wake = wake

    def __call__(self, script: str, payload: dict, timeout: float) -> dict:
        from agent.vm_command import execute_vm_command

        try:
            output = asyncio.run(
                execute_vm_command(
                    self.vm_config,
                    ["python3", "-c", script],
                    stdin=json.dumps(payload),
                    timeout=timeout,
                    wake=self.wake,
                    activity=False,
                    check=True,
                )
            )
        except Exception as exc:
            raise MirrorScriptError(f"node script failed: {type(exc).__name__}: {exc}") from exc
        return parse_script_output(output)

    def close(self) -> None:
        if not getattr(self.vm_config, "api_token", None):
            return
        if not str(getattr(self.vm_config, "vm_name", "") or "").startswith("ssh:"):
            return
        from agent.tools.ssh_exec import _SSH_POOL

        _SSH_POOL.close_idle(self.vm_config)


class ParamikoRunner:
    """Run node scripts over one idle-stop SSH client bounded by a deadline."""

    def __init__(self, client, deadline: float):
        self.client = client
        self.deadline = deadline

    def __call__(self, script: str, payload: dict, timeout: float) -> dict:
        from agent.tools.ssh_exec import _shell_quote

        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise MirrorScriptError("node script deadline exceeded")
        command = " ".join(_shell_quote(part) for part in ["python3", "-c", script])
        stdout, status = _run_paramiko_bounded(
            self.client, command, json.dumps(payload), min(timeout, remaining),
        )
        if status != 0:
            raise MirrorScriptError(f"node script exited {status}: {stdout[-400:]}")
        return parse_script_output(stdout)


def _run_paramiko_bounded(client, command: str, stdin: str, timeout: float) -> tuple[str, int]:
    channel = None
    try:
        channel = client.get_transport().open_session()
        channel.settimeout(timeout)
        channel.exec_command(command)
        if stdin:
            channel.sendall(stdin.encode("utf-8"))
        channel.shutdown_write()
        deadline = time.monotonic() + timeout
        output = bytearray()
        while True:
            if channel.recv_ready():
                output.extend(channel.recv(65536))
                continue
            if channel.exit_status_ready():
                while channel.recv_ready():
                    output.extend(channel.recv(65536))
                return output.decode("utf-8", errors="replace"), channel.recv_exit_status()
            if time.monotonic() >= deadline:
                raise MirrorScriptError("node script timed out")
            time.sleep(0.02)
    except MirrorScriptError:
        raise
    except Exception as exc:
        raise MirrorScriptError(f"node script transport failed: {type(exc).__name__}: {exc}") from exc
    finally:
        if channel is not None:
            try:
                channel.close()
            except Exception:
                pass


_SCRIPT_COMMON = r'''
import hashlib
import json
import os
import stat
import sys
import time

FSTAT_FIELDS = ("size", "mtime_ns", "ctime_ns", "inode", "mode", "uid", "gid", "nlink")


def stat_fields(st):
    return {
        "size": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        "ctime_ns": st.st_ctime_ns,
        "inode": st.st_ino,
        "mode": st.st_mode,
        "uid": st.st_uid,
        "gid": st.st_gid,
        "nlink": st.st_nlink,
    }


def inside_workspace(resolved, home_real):
    if resolved == home_real:
        return False
    try:
        return os.path.commonpath([resolved, home_real]) == home_real
    except ValueError:
        return False


def probe_file(path, home_real, small_max, allow_hash, budget=None, timing=None):
    resolved = os.path.realpath(os.path.expanduser(path))
    entry = {"resolved_path": resolved, "status": "ok", "content_key": None, "stat": None, "sha256": None}
    if not inside_workspace(resolved, home_real):
        entry["status"] = "outside"
        return entry
    content_key = os.path.relpath(resolved, home_real)
    if not content_key.startswith("../"):
        entry["content_key"] = content_key
    try:
        st = os.stat(resolved)
    except (FileNotFoundError, NotADirectoryError):
        entry["status"] = "missing"
        return entry
    except PermissionError:
        entry["status"] = "denied"
        return entry
    except OSError:
        entry["status"] = "error"
        return entry
    if not stat.S_ISREG(st.st_mode):
        entry["status"] = "dir"
        return entry
    fields = stat_fields(st)
    entry["stat"] = fields
    if not allow_hash or st.st_size > small_max:
        return entry
    if budget is not None and budget[0] < st.st_size:
        return entry
    started = time.monotonic()
    for _ in range(2):
        try:
            fd = os.open(resolved, os.O_RDONLY)
        except (FileNotFoundError, NotADirectoryError):
            entry["status"] = "missing"
            entry["stat"] = None
            return entry
        except PermissionError:
            entry["status"] = "denied"
            entry["stat"] = None
            return entry
        except OSError:
            entry["status"] = "error"
            entry["stat"] = None
            return entry
        try:
            before = os.fstat(fd)
            digest = hashlib.sha256()
            while True:
                chunk = os.read(fd, 262144)
                if not chunk:
                    break
                digest.update(chunk)
            after = os.fstat(fd)
        except OSError:
            entry["status"] = "error"
            entry["stat"] = None
            return entry
        finally:
            os.close(fd)
        if not stat.S_ISREG(before.st_mode):
            entry["status"] = "dir"
            entry["stat"] = None
            return entry
        if stat_fields(before) == stat_fields(after):
            entry["stat"] = stat_fields(after)
            entry["sha256"] = digest.hexdigest()
            entry["hash_ms"] = (time.monotonic() - started) * 1000.0
            if budget is not None:
                budget[0] -= st.st_size
            if timing is not None:
                timing["hash_ms"] += entry["hash_ms"]
            return entry
    entry["status"] = "error"
    entry["stat"] = None
    return entry


def emit(obj):
    sys.stdout.write(json.dumps(obj))
'''

_STAT_SCRIPT = _SCRIPT_COMMON + r'''
payload = json.loads(sys.stdin.read() or "{}")
home_real = os.path.realpath(os.path.expanduser(payload.get("workspace_home") or ""))
small_max = int(payload.get("small_file_max_bytes", 262144))
batch_max = int(payload.get("small_hash_batch_max_bytes", 2097152))
budget = [batch_max]
timing = {"hash_ms": 0.0}
results = []
for path in payload.get("paths", []):
    entry = probe_file(path, home_real, small_max, True, budget=budget, timing=timing)
    results.append(entry)
emit({"results": results, "hash_ms": timing["hash_ms"]})
'''

_UPLOAD_SCRIPT = _SCRIPT_COMMON + r'''
import http.client
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit


def upload_one(job):
    path = job["path"]
    result = {"path": path, "status": "error"}
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError as exc:
        result["error"] = "open:" + type(exc).__name__
        return result
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            result["error"] = "not_file"
            return result
        size = before.st_size
        small_max = int(job.get("small_file_max_bytes", 262144))
        want_sha = size <= small_max
        parts = urlsplit(job["put_url"])
        timeout = float(job.get("timeout", 300))
        conn_cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(parts.hostname, parts.port, timeout=timeout)
        request_path = parts.path + ("?" + parts.query if parts.query else "")
        headers = {
            "Host": parts.netloc,
            "Content-Length": str(size),
            "Content-Type": job.get("content_type", "application/octet-stream"),
            "Content-Disposition": job.get("content_disposition", "attachment"),
            "If-None-Match": "*",
        }
        conn.putrequest("PUT", request_path, skip_host=True, skip_accept_encoding=True)
        for name, value in headers.items():
            conn.putheader(name, value)
        conn.endheaders()
        md5 = hashlib.md5()
        sha = hashlib.sha256() if want_sha else None
        uploaded = 0
        while uploaded < size:
            chunk = os.read(fd, 262144)
            if not chunk:
                break
            md5.update(chunk)
            if sha is not None:
                sha.update(chunk)
            conn.send(chunk)
            uploaded += len(chunk)
        response = conn.getresponse()
        http_status = response.status
        response.read()
        conn.close()
        after = os.fstat(fd)
        result.update({
            "fstat": stat_fields(before),
            "fstat_after": stat_fields(after),
            "uploaded": uploaded,
            "md5": md5.hexdigest(),
            "sha256": sha.hexdigest() if sha is not None else None,
            "http_status": http_status,
            "size": size,
        })
        if http_status < 200 or http_status >= 300:
            result["error"] = "http_" + str(http_status)
        elif uploaded != size:
            result["error"] = "short_read"
        elif stat_fields(before) != stat_fields(after):
            result["error"] = "fstat_changed"
        else:
            result["status"] = "ok"
    except Exception as exc:
        result["error"] = type(exc).__name__ + ":" + str(exc)
    finally:
        os.close(fd)
    return result


payload = json.loads(sys.stdin.read() or "{}")
jobs = payload.get("jobs", [])
if jobs:
    with ThreadPoolExecutor(max_workers=min(8, len(jobs))) as pool:
        results = list(pool.map(upload_one, jobs))
else:
    results = []
emit({"results": results})
'''

_SCAN_SCRIPT = _SCRIPT_COMMON + r'''
payload = json.loads(sys.stdin.read() or "{}")
home_real = os.path.realpath(os.path.expanduser(payload.get("workspace_home") or ""))
state_dir = os.path.expanduser(payload.get("state_dir") or "")
roots = payload.get("roots") or []
small_max = int(payload.get("small_file_max_bytes", 262144))
extra_paths = payload.get("extra_paths") or []
manifest_path = os.path.join(state_dir, "manifest.json")
try:
    with open(manifest_path, "r", encoding="utf-8") as handle:
        manifest = json.load(handle)
    entries = manifest.get("entries") if isinstance(manifest, dict) and isinstance(manifest.get("entries"), dict) else {}
except Exception:
    entries = {}
timing = {"hash_ms": 0.0}
errors = []
dirty = {"added": [], "modified": [], "deleted": []}
known = {}
for resolved_path, saved in list(entries.items()):
    probe = probe_file(resolved_path, home_real, small_max, True, timing=timing)
    probe_path = probe.get("resolved_path") or resolved_path
    if probe["status"] == "ok":
        known[probe_path] = probe
        saved_stat = saved.get("stat") if isinstance(saved, dict) else None
        saved_sha = saved.get("sha256") if isinstance(saved, dict) else None
        if not isinstance(saved_stat, dict):
            dirty["modified"].append(probe)
            continue
        if any(saved_stat.get(field) != probe["stat"].get(field) for field in FSTAT_FIELDS):
            dirty["modified"].append(probe)
        elif probe["sha256"] is not None and saved_sha != probe["sha256"]:
            dirty["modified"].append(probe)
    elif probe["status"] in ("missing", "denied", "dir", "outside"):
        dirty["deleted"].append({"resolved_path": resolved_path, "renamed_to": None})
    else:
        errors.append({"path": resolved_path, "status": probe["status"]})
deleted_paths = {item["resolved_path"] for item in dirty["deleted"]}
for root in roots:
    root_path = os.path.join(home_real, root)
    if not os.path.isdir(root_path):
        continue
    for dirpath, dirnames, filenames in os.walk(root_path, followlinks=False):
        dirnames.sort()
        filenames.sort()
        for name in filenames:
            path = os.path.join(dirpath, name)
            if os.path.islink(path):
                continue
            resolved = os.path.realpath(path)
            if not inside_workspace(resolved, home_real):
                continue
            if resolved in known or resolved in deleted_paths:
                continue
            probe = probe_file(resolved, home_real, small_max, True, timing=timing)
            if probe["status"] == "ok":
                known[resolved] = probe
                dirty["added"].append(probe)
            elif probe["status"] == "error":
                errors.append({"path": resolved, "status": "error"})
tracked = {}
for path in extra_paths:
    probe = probe_file(path, home_real, small_max, True, timing=timing)
    tracked[probe.get("resolved_path") or path] = probe
added_by_inode = {}
for item in dirty["added"]:
    inode = (item.get("stat") or {}).get("inode")
    if inode:
        added_by_inode.setdefault(inode, []).append(item)
renamed = []
for item in dirty["deleted"]:
    saved = entries.get(item["resolved_path"])
    old_stat = saved.get("stat") if isinstance(saved, dict) else None
    inode = (old_stat or {}).get("inode")
    matches = added_by_inode.get(inode) if inode else None
    if matches:
        target = matches.pop(0)
        item["renamed_to"] = target["resolved_path"]
        target["renamed_from"] = item["resolved_path"]
        renamed.append({"from": item["resolved_path"], "to": target["resolved_path"]})
emit({"dirty": dirty, "renamed": renamed, "tracked": tracked, "errors": errors, "hash_ms": timing["hash_ms"]})
'''

_CHECKPOINT_SCRIPT = _SCRIPT_COMMON + r'''
payload = json.loads(sys.stdin.read() or "{}")
state_dir = os.path.expanduser(payload.get("state_dir") or "")
manifest_path = os.path.join(state_dir, "manifest.json")
try:
    with open(manifest_path, "r", encoding="utf-8") as handle:
        manifest = json.load(handle)
    entries = manifest.get("entries") if isinstance(manifest, dict) and isinstance(manifest.get("entries"), dict) else {}
except Exception:
    entries = {}
for path in payload.get("remove", []) or []:
    entries.pop(path, None)
for item in payload.get("add", []) or []:
    path = item.get("resolved_path")
    if not isinstance(path, str):
        continue
    entries[path] = {"stat": item.get("stat"), "sha256": item.get("sha256")}
os.makedirs(state_dir, exist_ok=True)
tmp_path = manifest_path + ".tmp"
with open(tmp_path, "w", encoding="utf-8") as handle:
    json.dump({"entries": entries}, handle)
os.replace(tmp_path, manifest_path)
emit({"ok": True, "count": len(entries)})
'''


def stat_paths(runner, paths: list[str], workspace_home: str, *, timeout: float = 30) -> dict:
    return run_node_script(
        runner,
        _STAT_SCRIPT,
        {
            "paths": list(paths),
            "workspace_home": workspace_home,
            "small_file_max_bytes": SMALL_FILE_MAX_BYTES,
            "small_hash_batch_max_bytes": SMALL_HASH_BATCH_MAX_BYTES,
        },
        timeout,
    )


def _verify_upload_result(result: Any, head: Any) -> tuple[bool, dict, Optional[str]]:
    if not isinstance(result, dict) or result.get("status") != "ok":
        return False, {}, str((result or {}).get("error") or "upload_failed") if isinstance(result, dict) else "upload_failed"
    before = result.get("fstat")
    after = result.get("fstat_after")
    if not isinstance(before, dict) or before != after:
        return False, {}, "fstat_changed"
    if not all(field in before for field in FSTAT_FIELDS):
        return False, {}, "fstat_incomplete"
    size = before.get("size")
    if not isinstance(size, int) or result.get("uploaded") != size:
        return False, {}, "uploaded_size_mismatch"
    md5 = str(result.get("md5") or "")
    if not re.fullmatch(r"[0-9a-f]{32}", md5):
        return False, {}, "md5_invalid"
    sha = result.get("sha256")
    if size <= SMALL_FILE_MAX_BYTES:
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
            return False, {}, "sha256_invalid"
    else:
        sha = None
    if not isinstance(head, dict) or head.get("ContentLength") != size:
        return False, {}, "uploaded_length_mismatch"
    etag = str(head.get("ETag") or "").strip('"').lower()
    if re.fullmatch(r"[0-9a-f]{32}", etag) and etag != md5:
        return False, {}, "uploaded_bytes_mismatch"
    fstat = {field: before[field] for field in FSTAT_FIELDS}
    return True, {"size": size, "sha256": sha, "fstat": fstat}, None


def _chunk_items(items: list[dict]) -> list[list[dict]]:
    """Bound one upload batch by file count and snapshot bytes."""
    chunks: list[list[dict]] = []
    current: list[dict] = []
    current_bytes = 0
    for item in items:
        size = int((item.get("stat") or {}).get("size") or 0)
        if current and (
            len(current) >= UPLOAD_BATCH_FILES or current_bytes + size > UPLOAD_BATCH_BYTES
        ):
            chunks.append(current)
            current = []
            current_bytes = 0
        current.append(item)
        current_bytes += max(0, size)
    if current:
        chunks.append(current)
    return chunks


def upload_mirror_items(
    runner,
    s3,
    bucket: str,
    *,
    owner_id: int,
    vm_name: str,
    items: list[dict],
    timeout: float,
) -> dict[str, dict]:
    """Upload dirty files through presigned PUTs, verify them and CAS pointers."""
    results: dict[str, dict] = {}
    prepared = []
    for item in items:
        path = item["resolved_path"]
        ph = path_hash(vm_name, path)
        vk = version_key(owner_id, ph)
        content_type = content_type_for(path)
        disposition = content_disposition_for(path)
        try:
            put_url = presign_put(s3, bucket, vk, content_type, disposition)
        except Exception as exc:
            results[path] = {"ok": False, "error": f"presign_failed:{type(exc).__name__}"}
            continue
        job = {
            "path": path,
            "put_url": put_url,
            "content_type": content_type,
            "content_disposition": disposition,
            "small_file_max_bytes": SMALL_FILE_MAX_BYTES,
            "timeout": max(1.0, min(UPLOAD_TIMEOUT_SECONDS, timeout)),
        }
        prepared.append((item, ph, vk, content_type, disposition, job))
    if not prepared:
        return results
    jobs = [entry[5] for entry in prepared]
    try:
        response = run_node_script(runner, _UPLOAD_SCRIPT, {"jobs": jobs}, timeout)
    except Exception as exc:
        logger.warning("file mirror upload batch failed jobs={}: {}", len(jobs), exc)
        for entry in prepared:
            results[entry[0]["resolved_path"]] = {"ok": False, "error": f"upload_script_failed:{type(exc).__name__}"}
        return results
    upload_results = response.get("results")
    if not isinstance(upload_results, list) or len(upload_results) != len(prepared):
        for entry in prepared:
            results[entry[0]["resolved_path"]] = {"ok": False, "error": "upload_result_mismatch"}
        return results
    def commit_one(pair):
        entry, upload_result = pair
        item, ph, vk, content_type, _disposition, _job = entry
        path = item["resolved_path"]
        try:
            head = s3.head_object(Bucket=bucket, Key=vk)
        except Exception as exc:
            return path, {"ok": False, "error": f"head_failed:{type(exc).__name__}"}
        ok, verified, error = _verify_upload_result(upload_result, head)
        if not ok:
            logger.warning("file mirror upload verify failed path={} key={} error={}", path, vk, error)
            return path, {"ok": False, "error": error}
        pointer = {
            "version_key": vk,
            "path_hash": ph,
            "content_type": content_type,
            "content_key": item.get("content_key"),
            **verified["fstat"],
            "sha256": verified["sha256"],
        }
        pkey = pointer_key(owner_id, ph)
        try:
            updated = put_pointer_cas(s3, bucket, pkey, pointer, old_etag=item.get("old_etag"))
        except Exception as exc:
            return path, {"ok": False, "error": f"pointer_put_failed:{type(exc).__name__}"}
        if not updated:
            return path, {"ok": False, "error": "pointer_cas_conflict"}
        return path, {"ok": True, "pointer": pointer, "version_key": vk}

    pairs = list(zip(prepared, upload_results, strict=True))
    with ThreadPoolExecutor(max_workers=min(UPLOAD_CONCURRENCY, len(pairs))) as pool:
        for path, result in pool.map(commit_one, pairs):
            results[path] = result
    return results


def catch_up_mirror(
    runner,
    s3,
    bucket: str,
    *,
    owner_id: int,
    vm_name: str,
    workspace_home: str,
    state_dir: str,
    roots=MIRROR_ROOTS,
    timeout: float = PRE_STOP_TIMEOUT_SECONDS,
) -> dict:
    """Reconcile changed root files and all pointer-tracked files before hibernate."""
    started = time.monotonic()
    deadline = started + timeout

    def remaining() -> float:
        left = deadline - time.monotonic()
        if left <= 0:
            raise MirrorCatchUpError("file mirror catch-up timed out")
        return left

    home_real = os.path.realpath(os.path.expanduser(workspace_home))
    pointers = list_owner_pointers(s3, bucket, home_real, owner_id)
    scan = run_node_script(
        runner,
        _SCAN_SCRIPT,
        {
            "workspace_home": home_real,
            "state_dir": state_dir,
            "roots": list(roots),
            "extra_paths": sorted(pointers.keys()),
            "small_file_max_bytes": SMALL_FILE_MAX_BYTES,
        },
        remaining(),
    )
    errors = scan.get("errors") or []
    if errors:
        raise MirrorCatchUpError(f"scan errors: {errors[:3]}")
    dirty = scan.get("dirty") or {}
    tracked = scan.get("tracked") or {}
    if not isinstance(dirty, dict) or not isinstance(tracked, dict):
        raise MirrorCatchUpError("invalid scan payload")
    items_by_path: dict[str, dict] = {}
    deletes: dict[str, str] = {}
    checkpoint_adds: dict[str, dict] = {}
    root_removes: set[str] = set()
    for kind in ("added", "modified"):
        for item in dirty.get(kind) or []:
            path = item.get("resolved_path")
            if not isinstance(path, str) or item.get("status") != "ok":
                continue
            snapshot = {
                "resolved_path": path,
                "content_key": item.get("content_key"),
                "stat": item.get("stat"),
                "sha256": item.get("sha256"),
            }
            pointer_entry = pointers.get(path)
            expected_hash = path_hash(vm_name, path)
            if pointer_entry is not None and pointer_matches_snapshot(
                pointer_entry["pointer"], snapshot, expected_hash
            ):
                checkpoint_adds[path] = snapshot
                continue
            items_by_path[path] = {
                **snapshot,
                "old_etag": pointer_entry["etag"] if pointer_entry is not None else None,
                "root": True,
            }
    for item in dirty.get("deleted") or []:
        path = item.get("resolved_path")
        if not isinstance(path, str):
            continue
        root_removes.add(path)
        pointer_entry = pointers.get(path)
        if pointer_entry is not None:
            deletes[path] = pointer_entry["pointer_key"]
    for path, pointer_entry in pointers.items():
        if path in items_by_path or path in root_removes:
            continue
        probe = tracked.get(path)
        if not isinstance(probe, dict):
            raise MirrorCatchUpError(f"missing tracked probe for {path}")
        status = probe.get("status")
        if status in ("missing", "denied", "dir", "outside"):
            deletes[path] = pointer_entry["pointer_key"]
            continue
        if status != "ok":
            raise MirrorCatchUpError(f"tracked probe failed for {path}: {status}")
        snapshot = {
            "resolved_path": path,
            "content_key": probe.get("content_key") or pointer_entry["pointer"].get("content_key"),
            "stat": probe.get("stat"),
            "sha256": probe.get("sha256"),
        }
        if pointer_matches_snapshot(
            pointer_entry["pointer"], snapshot, path_hash(vm_name, path)
        ):
            continue
        items_by_path[path] = {**snapshot, "old_etag": pointer_entry["etag"], "root": False}
    for _path, pkey in deletes.items():
        delete_pointer_key(s3, bucket, pkey)

    pending_removes = set(root_removes)

    def flush_checkpoint(additions: dict[str, dict]) -> None:
        nonlocal pending_removes
        if not additions and not pending_removes:
            return
        checkpoint_response = run_node_script(
            runner,
            _CHECKPOINT_SCRIPT,
            {
                "state_dir": state_dir,
                "add": [additions[path] for path in sorted(additions)],
                "remove": sorted(pending_removes),
            },
            remaining(),
        )
        if not checkpoint_response.get("ok"):
            raise MirrorCatchUpError("checkpoint update failed")
        pending_removes = set()

    uploaded = 0
    upload_items = list(items_by_path.values())
    flush_checkpoint(checkpoint_adds)
    for chunk in _chunk_items(upload_items):
        results = upload_mirror_items(
            runner,
            s3,
            bucket,
            owner_id=owner_id,
            vm_name=vm_name,
            items=chunk,
            timeout=remaining(),
        )
        chunk_adds: dict[str, dict] = {}
        first_error = None
        for item in chunk:
            path = item["resolved_path"]
            result = results.get(path)
            if not result or not result.get("ok"):
                first_error = first_error or f"{path}: {(result or {}).get('error')}"
                continue
            uploaded += 1
            pointer = result["pointer"]
            if item.get("root"):
                chunk_adds[path] = {
                    "resolved_path": path,
                    "content_key": pointer.get("content_key"),
                    "stat": {field: pointer.get(field) for field in FSTAT_FIELDS},
                    "sha256": pointer.get("sha256"),
                }
        if chunk_adds:
            flush_checkpoint(chunk_adds)
        if first_error is not None:
            raise MirrorCatchUpError(f"mirror upload failed: {first_error}")
    if not upload_items:
        flush_checkpoint({})
    return {
        "ok": True,
        "uploaded": uploaded,
        "deleted": len(deletes),
        "renamed": len(scan.get("renamed") or []),
        "elapsed_ms": round((time.monotonic() - started) * 1000.0, 1),
    }
