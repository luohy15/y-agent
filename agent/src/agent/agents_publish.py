#!/usr/bin/env python3
"""Publish one self-contained agents kernel tree.

A kernel is a plain directory with a global-instructions.md entrypoint, a
date version in VERSION, an English CHANGELOG.md whose latest heading matches
that version, references/skills/bin, and a KERNEL.sha256 manifest. Validation
is fail-closed: symlinks, cache files, leaked markers and dangling references
block packing. Dry-run is the default; callers never publish implicitly.
"""
import datetime
import gzip
import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import uuid


ENTRY = "global-instructions.md"
VERSION_FILE = "VERSION"
CHANGELOG_FILE = "CHANGELOG.md"
KERNEL_MANIFEST = "KERNEL.sha256"
ARCHIVE_MANIFEST = "MANIFEST.sha256"
SYNC_DIR = ".agents-sync"
DIR_MODE = 0o755
RESERVED_FILES = frozenset({KERNEL_MANIFEST, ARCHIVE_MANIFEST, "COMPOSITION.sha256"})
BASE_DEFAULT = Path("/Users/roy/luohy15")
KERNEL_DEFAULT = BASE_DEFAULT / ".agents"
USER_DEFAULT = BASE_DEFAULT / ".agents-user"
VIEW_DEFAULT = BASE_DEFAULT / ".agents-view"
S3_KERNEL_PREFIX = "s3:luohy15/.agents-archive/kernel"
DEFAULT_DENYLIST = USER_DEFAULT / "private-denylist.txt"
KERNEL_PREFIX = str(KERNEL_DEFAULT) + "/"
USER_PREFIX = str(USER_DEFAULT) + "/"


def _env_path(name, default):
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    return Path(raw).expanduser().absolute()


def default_kernel_path():
    return _env_path("AGENTS_KERNEL", KERNEL_DEFAULT)


def default_user_path():
    return _env_path("AGENTS_USER", USER_DEFAULT)


def default_view_path():
    return _env_path("AGENTS_VIEW", VIEW_DEFAULT)


def default_denylist_path():
    return default_user_path() / "private-denylist.txt"

DENY_CATEGORIES = {"personal", "organization", "credential"}
VERSION_RE = re.compile(r"^(\d{4})\.(\d{2})\.(\d{2})(?:\.(\d+))?$")
LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+?\.md)(?:#[^)]*)?\)")
TOK_RE = re.compile(r"`([^`]+)`")
CFG_PREFIXES = (KERNEL_PREFIX, ".agents/", "$Y_AGENTS_ROOT/", "references/", "skills/")
CACHE_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
CACHE_SUFFIXES = {".pyc", ".pyo"}


def safe_name(name):
    path = PurePosixPath(name)
    if (not name or name == "." or path.is_absolute() or str(path) != name
            or any(part in (".", "..") for part in path.parts)
            or any(c in name for c in "\n\r\\*?[]\x00")):
        raise ValueError("Unsafe relative path: " + repr(name))
    return path


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def _text(data, rel):
    if b"\x00" in data:
        raise ValueError("non-text file: " + rel)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("non-text file: " + rel) from None


def iter_files(root):
    """Yield (rel, bytes, mode), rejecting symlinks, non-files and caches."""
    root = Path(root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("kernel source is not a directory: " + str(root))
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        kept = []
        for name in sorted(dirnames):
            if name.startswith("."):
                continue
            path = Path(dirpath) / name
            rel = path.relative_to(root).as_posix()
            if path.is_symlink():
                raise ValueError("refusing symlink directory: " + rel)
            if name in CACHE_DIRS:
                raise ValueError("cache file in kernel: " + rel)
            kept.append(name)
        dirnames[:] = kept
        for name in sorted(filenames):
            if name.startswith("."):
                continue
            path = Path(dirpath) / name
            rel = path.relative_to(root).as_posix()
            safe_name(rel)
            if name in CACHE_DIRS or path.suffix in CACHE_SUFFIXES:
                raise ValueError("cache file in kernel: " + rel)
            if path.is_symlink():
                raise ValueError("refusing symlink: " + rel)
            if not path.is_file():
                raise ValueError("refusing non-regular file: " + rel)
            yield rel, path.read_bytes(), path.stat().st_mode


def parse_version(value):
    if not isinstance(value, str):
        raise ValueError("invalid kernel version: " + repr(value))
    match = VERSION_RE.fullmatch(value)
    if not match:
        raise ValueError("invalid kernel version: " + repr(value))
    year, month, day = (int(match.group(index)) for index in (1, 2, 3))
    try:
        datetime.date(year, month, day)
    except ValueError:
        raise ValueError("invalid kernel version date: " + repr(value)) from None
    suffix = match.group(4)
    if suffix is not None and (int(suffix) < 1 or suffix != str(int(suffix))):
        raise ValueError("invalid kernel version suffix: " + repr(value))
    return value


def read_version(data, rel=VERSION_FILE):
    text = _text(data, rel)
    lines = text.splitlines()
    if len(lines) != 1 or not lines[0].strip():
        raise ValueError("VERSION must contain one version line")
    return parse_version(lines[0].strip())


def validate_changelog(data, version, rel=CHANGELOG_FILE):
    text = _text(data, rel)
    heading = None
    in_fence = False
    for line in text.splitlines():
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = re.match(r"^##\s+(.+?)\s*$", line)
        if match:
            heading = match.group(1)
            break
    if heading is None:
        raise ValueError("CHANGELOG.md has no version heading")
    if heading.startswith("["):
        end = heading.find("]")
        if end < 0:
            raise ValueError("CHANGELOG.md latest heading is malformed")
        token = heading[1:end]
    else:
        parts = heading.split()
        token = parts[0] if parts else ""
    parse_version(token)
    if token != version:
        raise ValueError(f"CHANGELOG.md latest heading {token} does not match VERSION {version}")
    return token


def load_denylist(path=None):
    target = Path(path).expanduser() if path is not None else default_denylist_path()
    if target.is_symlink() or not target.is_file():
        raise ValueError("denylist missing: " + str(target))
    found = []
    for index, raw in enumerate(target.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        parts = raw.split("\t")
        if len(parts) < 3 or not parts[0].strip() or parts[1] not in DENY_CATEGORIES or not parts[2]:
            raise ValueError(f"bad denylist row: line={index}")
        try:
            compiled = re.compile(parts[2])
        except re.error:
            raise ValueError(f"bad denylist pattern: line={index}") from None
        found.append((parts[0], parts[1], compiled))
    return found


def scan_kernel(files, patterns):
    """Every denylist category blocks; errors name ids and hashes, never text."""
    errors = []
    for rel in sorted(files):
        text = _text(files[rel], rel)
        for pid, _category, compiled in patterns:
            if compiled.search(rel):
                errors.append(f"marker: {rel} id={pid} line=0 sha256={sha256(rel.encode())}")
            for index, line in enumerate(text.splitlines(), 1):
                if compiled.search(line):
                    errors.append(
                        f"marker: {rel} id={pid} line={index} sha256={sha256(line.encode())}")
    if errors:
        raise ValueError("scan blocked " + " ".join(errors))


def assert_no_pointers(files):
    for rel, data in files.items():
        if b"$Y_AGENTS_ROOT/local/" in data or b"$Y_AGENTS_ROOT/private/" in data or b"<overlay>" in data:
            raise ValueError("overlay pointer: " + rel)


def ref_candidates(token, file):
    target = token.strip().split("#")[0]
    if target.startswith(("http://", "https://")):
        return None
    if any(char in target for char in "<>*{}"):
        return None
    if target.startswith((USER_PREFIX, ".agents-user/", "$Y_AGENTS_USER/")):
        return None
    if target.startswith(KERNEL_PREFIX):
        target = target[len(KERNEL_PREFIX):]
    elif target.startswith(".agents/"):
        target = target.split(".agents/", 1)[1]
    elif target.startswith("$Y_AGENTS_ROOT/"):
        target = target[len("$Y_AGENTS_ROOT/"):]
    elif target.startswith(("$Y_AGENT_WORKSPACE", "pages/", "code/", "assets/", "/")):
        return None
    if "$" in target:
        return None
    found = []
    parts = file.split("/")
    if parts[0] == "skills" and len(parts) > 2:
        found.append(str(PurePosixPath("skills", parts[1], target)))
    found.append(str(PurePosixPath(file).parent / target))
    found.append(target)
    return [posixpath.normpath(item) for item in found]


def unresolved_refs(files):
    selected = set(files)
    found = []
    for rel in sorted(files):
        try:
            text = files[rel].decode("utf-8")
        except UnicodeDecodeError:
            continue
        tokens = [match.group(1) for match in LINK_RE.finditer(text)]
        tokens += [match.group(1) for match in TOK_RE.finditer(text)
                   if match.group(1).endswith(".md") and match.group(1).startswith(CFG_PREFIXES)]
        for token in tokens:
            candidates = ref_candidates(token, rel)
            if candidates is None:
                continue
            if not any(item in selected for item in candidates):
                found.append((rel, sha256(token.encode("utf-8"))))
    return found


def normalize_mode(mode):
    return 0o755 if mode & 0o111 else 0o644


def _mkdir_mode(path):
    """Create a directory and missing parents at DIR_MODE, ignoring umask."""
    missing = []
    current = Path(path)
    while not current.exists():
        missing.append(current)
        current = current.parent
    for item in reversed(missing):
        item.mkdir()
        os.chmod(item, DIR_MODE)


def compute_source_digest(files, modes):
    lines = [f"{rel}\t{sha256(files[rel])}\t{modes[rel]:04o}" for rel in sorted(files)]
    return sha256(("\n".join(lines) + "\n").encode("utf-8"))


def manifest_text(version, source_digest, files, modes):
    lines = [f"version\t{version}", f"source_digest\t{source_digest}"]
    for rel in sorted(files):
        lines.append(f"file\t{rel}\t{sha256(files[rel])}\t{modes[rel]:04o}")
    return "\n".join(lines) + "\n"


def parse_manifest(text):
    version = digest = None
    files = {}
    for line in text.splitlines():
        cols = line.split("\t")
        if cols[0] == "version" and len(cols) == 2 and version is None:
            version = parse_version(cols[1])
        elif cols[0] == "source_digest" and len(cols) == 2 and digest is None:
            if not re.fullmatch(r"[0-9a-f]{64}", cols[1]):
                raise ValueError("Malformed kernel manifest source_digest")
            digest = cols[1]
        elif cols[0] == "file" and len(cols) == 4:
            rel, value, mode = cols[1], cols[2], cols[3]
            safe_name(rel)
            if rel in files or not re.fullmatch(r"[0-9a-f]{64}", value):
                raise ValueError("Malformed kernel manifest file row")
            if not re.fullmatch(r"[0-7]{4}", mode):
                raise ValueError("Malformed kernel manifest mode")
            files[rel] = (value, mode)
        else:
            raise ValueError("Malformed kernel manifest row")
    if version is None or digest is None:
        raise ValueError("Malformed kernel manifest")
    return {"version": version, "source_digest": digest, "files": files}


def parse_legacy_manifest(text):
    digest = None
    files = {}
    for line in text.splitlines():
        cols = line.split("\t")
        if cols[0] == "scope" and len(cols) == 2:
            continue
        if cols[0] == "source_digest" and len(cols) == 2 and re.fullmatch(r"[0-9a-f]{64}", cols[1]):
            digest = cols[1]
        elif cols[0] == "file" and len(cols) == 6:
            rel, value = cols[1], cols[5]
            safe_name(rel)
            if rel in files or not re.fullmatch(r"[0-9a-f]{64}", value):
                raise ValueError("Malformed legacy manifest file row")
            files[rel] = (value, "0644")
        elif cols[0] == "effective" and len(cols) == 3 and re.fullmatch(r"[0-9a-f]{64}", cols[2]):
            continue
        else:
            raise ValueError("Malformed or cross-scope composition manifest")
    if digest is None:
        raise ValueError("Malformed legacy manifest")
    return {"version": None, "source_digest": digest, "files": files}


def _read_tree_version(tree):
    version = tree / VERSION_FILE
    if version.is_symlink() or not version.is_file():
        return None
    try:
        return read_version(version.read_bytes())
    except (OSError, ValueError):
        return None


def _read_installed_manifest(tree, metadata=None):
    paths = [(tree / KERNEL_MANIFEST, parse_manifest)]
    if metadata is not None:
        paths.insert(0, (metadata / KERNEL_MANIFEST, parse_manifest))
    for path, parser in paths:
        if path.is_symlink():
            raise ValueError("Malformed kernel manifest: symlink " + str(path))
        if path.is_file():
            return parser(path.read_text(encoding="utf-8"))
    legacy_paths = [tree / "COMPOSITION.sha256"]
    if metadata is not None:
        legacy_paths.append(metadata / "COMPOSITION.sha256")
    for path in legacy_paths:
        if path.is_symlink():
            raise ValueError("Malformed legacy manifest: symlink " + str(path))
        if path.is_file():
            manifest = parse_legacy_manifest(path.read_text(encoding="utf-8"))
            if manifest["version"] is None:
                manifest["version"] = _read_tree_version(tree)
            return manifest
    if tree.is_dir():
        version = _read_tree_version(tree)
        if version is not None:
            return {"version": version, "source_digest": None, "files": {}}
    return None


def changed_files(old, new):
    old_files = old["files"] if old else {}
    new_files = new["files"]
    changed = []
    for rel in sorted(set(old_files) | set(new_files)):
        old_entry = old_files.get(rel)
        new_entry = new_files.get(rel)
        if old_entry is None:
            changed.append(("+", rel))
        elif new_entry is None:
            changed.append(("-", rel))
        elif old_entry != new_entry:
            changed.append(("~", rel))
    return changed


def format_install_result(result):
    if result.get("status") == "unchanged":
        return "unchanged"
    old = result.get("old_version") or "unknown"
    new = result.get("new_version") or "unknown"
    changed = result.get("changed") or []
    lines = [f"{old} -> {new}"]
    counts = {kind: sum(1 for entry in changed if entry[0] == kind) for kind in ("+", "~", "-")}
    lines.append(f"changed: added={counts['+']} modified={counts['~']} removed={counts['-']}")
    lines.extend(f"{kind} {rel}" for kind, rel in changed)
    return "\n".join(lines)


def _pack(files, modes, manifest):
    bodies = {rel: (data, normalize_mode(modes[rel])) for rel, data in files.items()}
    bodies[KERNEL_MANIFEST] = (manifest.encode("utf-8"), 0o644)
    directories = set()
    for name in bodies:
        directories.update(str(parent) for parent in PurePosixPath(name).parents if str(parent) != ".")
    if directories.intersection(bodies):
        raise ValueError("Required directory conflicts with file")
    file_manifest = "".join(
        sha256(body) + "  " + name + "\n" for name, (body, _mode) in sorted(bodies.items())).encode()
    bodies[ARCHIVE_MANIFEST] = (file_manifest, 0o644)
    output = io.BytesIO()
    with gzip.GzipFile(fileobj=output, mode="wb", filename="", mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode="w", format=tarfile.USTAR_FORMAT) as archive:
            names = sorted(directories | bodies.keys())
            for name in names:
                member = tarfile.TarInfo(name)
                if name in directories:
                    member.type = tarfile.DIRTYPE
                    member.mode = 0o755
                    archive.addfile(member)
                else:
                    body, member.mode = bodies[name]
                    member.size = len(body)
                    archive.addfile(member, io.BytesIO(body))
    return output.getvalue()


def inventory_output(out, allowed):
    directories = {str(parent) for rel in allowed for parent in PurePosixPath(rel).parents if str(parent) != "."}
    for path in out.rglob("*"):
        rel = path.relative_to(out).as_posix()
        if path.is_symlink():
            raise ValueError("symlink output: " + rel)
        if path.is_dir():
            if rel not in directories:
                raise ValueError("unexpected output directory: " + rel)
        elif not path.is_file() or rel not in allowed:
            raise ValueError("unexpected output path: " + rel)


def write_tree(out, files, modes, manifest):
    out = Path(out).expanduser().absolute()
    manifest_info = parse_manifest(manifest)
    if out.is_symlink():
        raise ValueError("refusing symlink output")
    if out.exists() and not out.is_dir():
        raise ValueError("refusing non-directory output")
    previous = None
    legacy_manifest = out / "COMPOSITION.sha256"
    if out.exists():
        previous = _read_installed_manifest(out)
        if previous is None:
            raise ValueError("missing or non-regular kernel manifest")
        if previous["version"] == manifest_info["version"]:
            if previous["source_digest"] != manifest_info["source_digest"]:
                raise ValueError(
                    f"kernel version {manifest_info['version']} already exported with different content; bump VERSION")
            return "unchanged"
        inventory_output(out, set(previous["files"]) | set(files) | {KERNEL_MANIFEST, "COMPOSITION.sha256"})
        for rel in files:
            dest = out / rel
            if dest.is_dir() or any(parent.is_file() for parent in dest.parents if parent != out):
                raise ValueError("output path type conflict: " + rel)
    _mkdir_mode(out)
    for rel, data in files.items():
        dest = out / rel
        _mkdir_mode(dest.parent)
        dest.write_bytes(data)
        os.chmod(dest, normalize_mode(modes[rel]))
    if previous:
        for rel in sorted(set(previous["files"]) - set(files)):
            dest = out / rel
            if dest.is_file() and not dest.is_symlink():
                dest.unlink()
    if legacy_manifest.is_file() and not legacy_manifest.is_symlink():
        legacy_manifest.unlink()
    for path in sorted(out.rglob("*"), key=lambda item: len(item.parts), reverse=True):
        if path.is_dir() and not path.is_symlink():
            if not any(path.iterdir()):
                path.rmdir()
            else:
                os.chmod(path, DIR_MODE)
    os.chmod(out, DIR_MODE)
    dest = out / KERNEL_MANIFEST
    dest.write_text(manifest, encoding="utf-8")
    os.chmod(dest, 0o644)
    return "installed"


def _refuse_inside(source, out):
    source = Path(source).resolve(strict=True)
    out = Path(out).expanduser().absolute()
    if any(path.is_symlink() for path in (out, *out.parents)):
        raise ValueError("refusing symlink output ancestry")
    if out == source or source in out.parents or out in source.parents:
        raise ValueError("refusing an output inside or above the source")
    return source, out


def assemble(source, denylist=None, out=None):
    """Validate one kernel tree and build its deterministic archive."""
    source = Path(source).resolve(strict=True)
    if not source.is_dir():
        raise ValueError("kernel source is not a directory: " + str(source))
    files, modes = {}, {}
    for rel, data, mode in iter_files(source):
        if rel in RESERVED_FILES:
            raise ValueError("reserved kernel file: " + rel)
        if rel in files:
            raise ValueError("duplicate kernel file: " + rel)
        files[rel] = data
        modes[rel] = normalize_mode(mode)
    for required in (ENTRY, VERSION_FILE, CHANGELOG_FILE):
        if required not in files:
            raise ValueError("kernel is missing " + required)
    if not _text(files[ENTRY], ENTRY).strip():
        raise ValueError("empty kernel entrypoint: " + ENTRY)
    version = read_version(files[VERSION_FILE])
    validate_changelog(files[CHANGELOG_FILE], version)
    patterns = load_denylist(denylist)
    scan_kernel(files, patterns)
    assert_no_pointers(files)
    unresolved = unresolved_refs(files)
    if unresolved:
        rel, token = unresolved[0]
        raise ValueError(f"unresolved ref {rel} sha256={token}")
    source_digest = compute_source_digest(files, modes)
    manifest = manifest_text(version, source_digest, files, modes)
    archive = _pack(files, modes, manifest)
    summary = (f"kernel: version={version} source_digest={source_digest} "
               f"sha256={sha256(archive)} files={len(files)} bytes={len(archive)} "
               f"scan=clean refs=closed")
    result = {"version": version, "files": files, "modes": modes,
              "manifest": manifest, "source_digest": source_digest,
              "archive": archive, "summary": summary}
    if out is not None:
        source, out = _refuse_inside(source, out)
        result["status"] = write_tree(out, files, modes, manifest)
    return result


def build_archive(source, **kwargs):
    return assemble(source, **kwargs)["archive"]


def compose_to(source, out, **kwargs):
    return assemble(source, out=out, **kwargs)


def export_kernel(source, out, denylist=None):
    return assemble(source, denylist=denylist, out=out)


def assess_freshness(source, effective, denylist=None):
    """True freshness is the kernel digest in the effective KERNEL.sha256."""
    current = assemble(source, denylist=denylist)
    effective = Path(effective)
    manifest_path = effective / KERNEL_MANIFEST
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError("missing kernel manifest")
    recorded = parse_manifest(manifest_path.read_text(encoding="utf-8"))
    entry = effective / ENTRY
    if entry.is_symlink() or not entry.is_file():
        raise ValueError("missing effective entrypoint")
    expected = {rel: sha256(data) for rel, data in current["files"].items()}
    recorded_hashes = {rel: value for rel, (value, _mode) in recorded["files"].items()}
    actual = sha256(entry.read_bytes())
    return {
        "source_fresh": recorded["source_digest"] == current["source_digest"],
        "entrypoint_match": recorded_hashes.get(ENTRY) == actual,
        "effective_match": recorded_hashes == expected and all(
            (effective / rel).is_file() and not (effective / rel).is_symlink()
            and sha256((effective / rel).read_bytes()) == value
            for rel, value in expected.items()),
        "recorded_version": recorded["version"],
        "current_version": current["version"],
        "recorded_source_digest": recorded["source_digest"],
        "current_source_digest": current["source_digest"],
    }


def extract_verified(data, stage):
    files = set()
    directories = set()
    seen = set()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for member in archive:
            safe_name(member.name)
            if member.name in seen or not (member.isfile() or member.isdir()):
                raise ValueError("Duplicate or special archive entry: " + member.name)
            if member.name == ".synced-sha256":
                raise ValueError("Archive contains a sync stamp")
            seen.add(member.name)
            target = stage / member.name
            if member.isdir():
                _mkdir_mode(target)
                directories.add(member.name)
            else:
                _mkdir_mode(target.parent)
                with target.open("xb") as output:
                    shutil.copyfileobj(archive.extractfile(member), output)
                target.chmod(0o755 if member.mode & 0o111 else 0o644)
                files.add(member.name)
    expected_dirs = {str(parent) for name in files
                     for parent in PurePosixPath(name).parents if str(parent) != "."}
    if directories != expected_dirs:
        raise ValueError("Unexpected archive directory")
    manifest = stage / ARCHIVE_MANIFEST
    if manifest.is_symlink() or not manifest.is_file():
        raise ValueError("Archive is missing " + ARCHIVE_MANIFEST)
    expected = set()
    for line in manifest.read_text().splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
        if not match:
            raise ValueError("Malformed manifest")
        digest, name = match.groups()
        safe_name(name)
        if name in expected or name == ARCHIVE_MANIFEST or name not in files:
            raise ValueError("Invalid manifest entry: " + name)
        expected.add(name)
        if sha256((stage / name).read_bytes()) != digest:
            raise ValueError("Manifest mismatch: " + name)
    if files != expected | {ARCHIVE_MANIFEST}:
        raise ValueError("Manifest does not cover every file")
    kernel_manifest = stage / KERNEL_MANIFEST
    if kernel_manifest.is_symlink() or not kernel_manifest.is_file():
        raise ValueError("Archive is missing " + KERNEL_MANIFEST)
    parsed = parse_manifest(kernel_manifest.read_text(encoding="utf-8"))
    staged = files - {ARCHIVE_MANIFEST, KERNEL_MANIFEST}
    if set(parsed["files"]) != staged:
        raise ValueError("Kernel manifest does not cover every file")
    for rel, (digest, mode) in parsed["files"].items():
        path = stage / rel
        if path.is_symlink() or not path.is_file():
            raise ValueError("Kernel manifest entry is not a file: " + rel)
        if sha256(path.read_bytes()) != digest:
            raise ValueError("Kernel manifest mismatch: " + rel)
        if f"{normalize_mode(path.stat().st_mode):04o}" != mode:
            raise ValueError("Kernel manifest mode mismatch: " + rel)
    for required in (ENTRY, VERSION_FILE, CHANGELOG_FILE):
        if required not in parsed["files"]:
            raise ValueError("Archive is missing " + required)
    version = read_version((stage / VERSION_FILE).read_bytes())
    if version != parsed["version"]:
        raise ValueError("Archive version does not match manifest")
    validate_changelog((stage / CHANGELOG_FILE).read_bytes(), version)
    return parsed


def _sudo_owner():
    if os.geteuid() != 0:
        return None
    raw = (os.environ.get("SUDO_UID") or "").strip()
    if not raw.isdigit():
        return None
    return int(raw)


def _ensure_zone_dir(path, mode, owner):
    if path.is_symlink():
        raise ValueError("refusing symlink directory: " + str(path))
    if path.exists():
        if not path.is_dir():
            raise ValueError("not a directory: " + str(path))
        return False
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, mode)
    if owner is not None:
        os.chown(path, owner, -1)
    return True


def install_archive(data, target, expected_digest=None, source=None):
    digest = sha256(data)
    if expected_digest is not None and digest != expected_digest:
        raise ValueError("Archive digest mismatch")
    target = Path(target).expanduser().absolute()
    if source is not None:
        _refuse_inside(source, target)
    real = target.resolve()
    base = real.parent
    owner = _sudo_owner()
    _ensure_zone_dir(base, 0o755, owner)
    lock = real.with_name(real.name + ".publish-lock")
    lock.mkdir()  # Fail closed if another publisher or an interrupted swap owns it.
    user_zone = _env_path("AGENTS_USER", base / ".agents-user")
    view = _env_path("AGENTS_VIEW", base / ".agents-view")
    metadata = base / SYNC_DIR
    stage = real.with_name(real.name + ".staging." + uuid.uuid4().hex)
    previous = real.with_name(real.name + ".prev." + uuid.uuid4().hex)
    try:
        _ensure_zone_dir(user_zone, 0o700, owner)
        _ensure_zone_dir(view, 0o700, owner)
        _ensure_zone_dir(metadata, 0o755, None)
        if real.exists() and not real.is_dir():
            raise ValueError("Target is not a directory")
        stamp = metadata / "synced-sha256"
        manifest = metadata / ARCHIVE_MANIFEST
        old = _read_installed_manifest(real, metadata)
        if real.is_dir() and manifest.is_file() and stamp.is_file() and stamp.read_text().strip() == digest:
            return {"status": "unchanged", "old_version": old["version"] if old else None,
                    "new_version": old["version"] if old else None, "changed": []}
        stage.mkdir()
        os.chmod(stage, DIR_MODE)
        parsed = extract_verified(data, stage)
        old_version = old["version"] if old else None
        old_digest = old["source_digest"] if old else None
        new_version = parsed["version"]
        new_digest = parsed["source_digest"]
        if old_version == new_version and old_digest != new_digest:
            raise ValueError(
                f"kernel version {new_version} already installed with different content; bump VERSION")
        if old_version == new_version and old_digest == new_digest and real.is_dir():
            return {"status": "unchanged", "old_version": old_version,
                    "new_version": new_version, "changed": []}
        changed = changed_files(old, parsed)
        saved_metadata = {path: path.read_bytes() if path.exists() else None
                          for path in (manifest, stamp, metadata / KERNEL_MANIFEST)}
        had_previous = real.exists()
        moved_previous = False
        try:
            (metadata / KERNEL_MANIFEST).write_bytes((stage / KERNEL_MANIFEST).read_bytes())
            shutil.move(str(stage / ARCHIVE_MANIFEST), str(manifest))
            stamp.write_text(digest + "\n")
            if had_previous:
                os.rename(real, previous)
                moved_previous = True
            os.rename(stage, real)
        except BaseException:
            # A failed swap must not leave a stamp that makes its retry a no-op.
            for path, content in saved_metadata.items():
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(content)
            if moved_previous:
                os.rename(previous, real)
            raise
        if had_previous:
            shutil.rmtree(previous)
        # Under the exclusive lock, only remove siblings from our UUID naming scheme.
        for sibling in real.parent.iterdir():
            suffix = sibling.name.removeprefix(real.name)
            if re.fullmatch(r"\.(staging|prev)\.[0-9a-f]{32}", suffix):
                if sibling.is_dir() and not sibling.is_symlink():
                    shutil.rmtree(sibling)
        return {"status": "installed", "old_version": old_version,
                "new_version": new_version, "changed": changed,
                "archive_digest": digest}
    finally:
        if stage.exists():
            shutil.rmtree(stage)
        lock.rmdir()


def _remote_digest(digest):
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Invalid remote archive identity")
    return digest


def remote_command(digest):
    """Command that checks whether a target already holds this archive digest."""
    _remote_digest(digest)
    precheck = f'''import os, pathlib, sys
digest = sys.argv[1]
kernel = pathlib.Path(os.environ.get("AGENTS_KERNEL") or {str(KERNEL_DEFAULT)!r})
real = kernel.resolve()
if real.with_name(real.name + ".publish-lock").exists():
    sys.exit("Publisher lock exists; inspect interrupted or concurrent publication")
metadata = real.parent / {SYNC_DIR!r}
stamp = metadata / "synced-sha256"
if real.is_dir() and (metadata / "MANIFEST.sha256").is_file() and (metadata / "KERNEL.sha256").is_file() and stamp.is_file() and stamp.read_text().strip() == digest:
    print("unchanged")
    sys.exit(0)
sys.exit(3)
'''
    return "python3 -I -c " + shlex.quote(precheck) + " " + digest


def receive_command(digest, receiver):
    """Command that installs the archive streamed on stdin after verifying digest."""
    _remote_digest(digest)
    return "python3 -I -c " + shlex.quote(receiver) + " --receive " + digest


def receiver_source():
    """Send this stdlib-only module, not CLI dependencies, to the receiver."""
    return (Path(__file__).read_text()
            + '\nimport sys\n'
            + 'try:\n'
            + '    print(format_install_result(install_archive(sys.stdin.buffer.read(), default_kernel_path(), sys.argv[2])))\n'
            + 'except Exception as error:\n'
            + '    print("install failed: " + str(error), file=sys.stderr)\n'
            + '    raise SystemExit(1)\n')


def publish_alias(alias):
    if (not isinstance(alias, str) or alias in ("default", "ec2")
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", alias)):
        raise ValueError("Invalid publishing node: " + str(alias))
    return alias


def publish_archives(archive, targets):
    aliases = [publish_alias(target) for target in targets]
    if not aliases:
        raise ValueError("no publish targets")
    if len(aliases) != len(set(aliases)):
        raise ValueError("duplicate publish target")
    digest = sha256(archive)
    with tempfile.TemporaryDirectory(prefix="publish-agents-") as temporary:
        paths = {}
        for name, data in (("tree.tar.gz", archive), ("sha256", (digest + "  tree.tar.gz\n").encode())):
            path = Path(temporary) / name
            path.write_bytes(data)
            paths[name] = path
        for name in ("tree.tar.gz", "sha256"):
            subprocess.run(
                ["rclone", "copyto", str(paths[name]), f"{S3_KERNEL_PREFIX}/{name}"], check=True)
    precheck = remote_command(digest)
    receive = receive_command(digest, receiver_source())
    for node in aliases:
        checked = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", node, precheck],
            stdin=subprocess.DEVNULL)
        if checked.returncode == 0:
            continue
        if checked.returncode != 3:
            raise subprocess.CalledProcessError(checked.returncode, checked.args)
        subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", node, receive],
            input=archive, check=True)
