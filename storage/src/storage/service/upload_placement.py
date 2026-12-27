"""Upload placement rules shared by the file service and remote nodes (todo 5103).

Bytes are streamed into a hidden part file beside the destination, verified
against the authorized size and Base64 SHA-256, then committed under the
destination directory's ``flock`` with the historical ``os.replace`` (overwrite
acknowledged) or ``os.link`` (no overwrite) rule. Stale part files are removed
while the directory lock is held.

The control-plane transfer path SFTPs bytes to the target node and runs the
self-contained remote scripts below; ``place_local_stream`` applies the same
rules directly on the default node's local filesystem.
"""

from __future__ import annotations

import base64
import fcntl
import hashlib
import os
import stat
import time
from typing import BinaryIO

PART_PREFIX = ".yupload."
PART_SUFFIX = ".part"
PART_STALE_SECONDS = 900
_READ_BLOCK = 262144
DID_NOT_FINISH = "The upload did not finish. Select the file again."
CHECKSUM_MISMATCH = "The uploaded file did not match the declared size and checksum."


class ChecksumMismatch(Exception):
    """The streamed bytes did not match the authorized size and checksum."""


def resolve_local_directory(dest_dir: str, work_dir: str = "") -> str:
    """Resolve the destination directory like the historical SSH placement.

    ``~`` expands on the node; a relative path resolves against the upload
    row's ``work_dir`` (or the node's home when no work dir was recorded).
    """
    directory = os.path.expanduser(dest_dir)
    if not os.path.isabs(directory):
        base = os.path.expanduser(work_dir) if work_dir else os.path.expanduser("~")
        directory = os.path.join(base, directory)
    return os.path.abspath(directory)


def part_path(directory: str, upload_id: str, lease_token: str) -> str:
    return os.path.join(directory, f"{PART_PREFIX}{upload_id}.{lease_token}{PART_SUFFIX}")


def _digest(path: str) -> str:
    digest = hashlib.sha256()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        for block in iter(lambda: stream.read(_READ_BLOCK), b""):
            digest.update(block)
    return base64.b64encode(digest.digest()).decode("ascii")


def _matches(path: str, size_bytes: int, checksum_sha256_b64: str) -> bool:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_size != size_bytes:
        return False
    return _digest(path) == checksum_sha256_b64


def cleanup_stale_parts(directory: str, *, now: float | None = None) -> int:
    """Remove part files abandoned for longer than the placement stale window."""
    stamp = time.time() if now is None else now
    removed = 0
    for entry in os.scandir(directory):
        if not (entry.name.startswith(PART_PREFIX) and entry.name.endswith(PART_SUFFIX)):
            continue
        try:
            if entry.stat(follow_symlinks=False).st_mtime < stamp - PART_STALE_SECONDS:
                os.unlink(entry.path)
                removed += 1
        except FileNotFoundError:
            pass
    return removed


def place_local_stream(
    stream: BinaryIO,
    *,
    upload_id: str,
    lease_token: str,
    dest_dir: str,
    filename: str,
    size_bytes: int,
    expected_checksum_sha256_b64: str,
    overwrite_ack: bool,
    work_dir: str = "",
) -> str:
    """Stream ``stream`` into ``dest_dir/filename`` under the placement rules.

    Returns one of ``saved``, ``already_placed``, ``destination_changed``,
    ``not_a_directory``, ``checksum_mismatch`` or ``error``.
    """
    directory = resolve_local_directory(dest_dir, work_dir)
    try:
        os.makedirs(directory, exist_ok=True)
    except (NotADirectoryError, FileExistsError):
        return "not_a_directory"
    except OSError:
        return "error"
    try:
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return "error"
    part = None
    try:
        fcntl.flock(directory_fd, fcntl.LOCK_EX)
        cleanup_stale_parts(directory)
        destination = os.path.join(directory, filename)
        if _matches(destination, size_bytes, expected_checksum_sha256_b64):
            return "already_placed"
        if not overwrite_ack:
            try:
                os.lstat(destination)
            except FileNotFoundError:
                pass
            else:
                return "destination_changed"
        part_candidate = part_path(directory, upload_id, lease_token)
        try:
            fd = os.open(
                part_candidate,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                0o600,
            )
        except OSError:
            return "error"
        part = part_candidate
        digest = hashlib.sha256()
        total = 0
        try:
            with os.fdopen(fd, "wb") as output:
                while True:
                    block = stream.read(_READ_BLOCK)
                    if not block:
                        break
                    total += len(block)
                    if total > size_bytes:
                        raise ChecksumMismatch()
                    digest.update(block)
                    output.write(block)
                output.flush()
                os.fsync(output.fileno())
            if (
                total != size_bytes
                or base64.b64encode(digest.digest()).decode("ascii")
                != expected_checksum_sha256_b64
            ):
                raise ChecksumMismatch()
            if overwrite_ack:
                os.replace(part, destination)
            else:
                try:
                    os.link(part, destination)
                except FileExistsError:
                    if _matches(destination, size_bytes, expected_checksum_sha256_b64):
                        return "already_placed"
                    return "destination_changed"
            os.fsync(directory_fd)
            return "saved"
        except ChecksumMismatch:
            return "checksum_mismatch"
        except OSError:
            return "error"
    except OSError:
        return "error"
    finally:
        if part is not None:
            try:
                os.unlink(part)
            except FileNotFoundError:
                pass
        try:
            os.close(directory_fd)
        except OSError:
            pass


_REMOTE_HELPERS = r'''
import base64
import fcntl
import hashlib
import json
import os
import stat
import sys
import time

PART_STALE_SECONDS = 900
READ_BLOCK = 262144


def digest(path):
    h = hashlib.sha256()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        for block in iter(lambda: stream.read(READ_BLOCK), b""):
            h.update(block)
    return base64.b64encode(h.digest()).decode("ascii")


def matches(path, job):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_size != job["size_bytes"]:
        return False
    return digest(path) == job["expected_checksum_sha256_b64"]


def cleanup(directory):
    now = time.time()
    for entry in os.scandir(directory):
        if not (entry.name.startswith(".yupload.") and entry.name.endswith(".part")):
            continue
        try:
            if entry.stat(follow_symlinks=False).st_mtime < now - PART_STALE_SECONDS:
                os.unlink(entry.path)
        except FileNotFoundError:
            pass


def destination_check(directory, job):
    destination = os.path.join(directory, job["filename"])
    if matches(destination, job):
        return "already_placed"
    if not job["overwrite_ack"]:
        try:
            os.lstat(destination)
        except FileNotFoundError:
            pass
        else:
            return "destination_changed"
    return None
'''

REMOTE_PREPARE_SCRIPT = _REMOTE_HELPERS + r'''
try:
    job = json.load(sys.stdin)
    directory = os.path.abspath(os.path.expanduser(job["dest_dir"]))
    try:
        os.makedirs(directory, exist_ok=True)
    except (NotADirectoryError, FileExistsError):
        print(json.dumps({"result": "not_a_directory", "directory": ""}))
        sys.exit(0)
    directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory_fd, fcntl.LOCK_EX)
        cleanup(directory)
        result = destination_check(directory, job)
        if result is None:
            result = "ready"
    finally:
        os.close(directory_fd)
    print(json.dumps({"result": result, "directory": directory}))
except Exception:
    print(json.dumps({"result": "error", "directory": ""}))
'''

REMOTE_PLACEMENT_SCRIPT = _REMOTE_HELPERS + r'''
def run():
    job = json.load(sys.stdin)
    directory = job["directory"]
    part = os.path.join(
        directory,
        ".yupload." + job["upload_id"] + "." + job["lease_token"] + ".part",
    )
    destination = os.path.join(directory, job["filename"])
    directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory_fd, fcntl.LOCK_EX)
        cleanup(directory)
        result = destination_check(directory, job)
        if result is not None:
            return result
        try:
            info = os.lstat(part)
        except FileNotFoundError:
            return "error"
        if not stat.S_ISREG(info.st_mode):
            return "error"
        if info.st_size != job["size_bytes"] or digest(part) != job["expected_checksum_sha256_b64"]:
            return "checksum_mismatch"
        os.chmod(part, 0o600)
        if job["overwrite_ack"]:
            os.replace(part, destination)
        else:
            try:
                os.link(part, destination)
            except FileExistsError:
                return "already_placed" if matches(destination, job) else "destination_changed"
        os.fsync(directory_fd)
        return "saved"
    finally:
        try:
            os.unlink(part)
        except FileNotFoundError:
            pass
        os.close(directory_fd)


try:
    result = run()
except Exception:
    result = "error"
print(json.dumps({"result": result}))
'''
