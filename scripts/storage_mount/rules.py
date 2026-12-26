"""Path classification rules for the todo 5069 workspace storage cutover.

The authority is assets/5069-file-cdn-fallback/proposal-5069-storage-architecture.md
(sections "纳入、排除与保留前缀" and "共存护栏").  Keep this module dependency-free
so every T1/T2/T3/T5 tool uses the same selection boundary.
"""
from __future__ import annotations

import posixpath

RESERVED_PREFIXES = (
    "voice/",
    "voice-parts/",
    ".agents-archive/",
    "lifelog/link/",
    "files-v/",
    "files-p/",
)

HISTORICAL_PREFIXES = (
    ".cache/",
    ".cloudflare/",
    ".pytest_cache/",
    ".ruff_cache/",
    ".secrets/",
    "tmp/",
    "cache/",
)

SENSITIVE_PREFIXES = (
    ".credentials/",
    ".secrets/",
    ".cloudflare/",
    "assets/secrets/",
)
SENSITIVE_NAMES = {".env", ".env.local", "auth.json"}
SENSITIVE_EXACT = {"agent/claude-code/.claude.json"}

INCLUDED_PREFIXES = (
    "pages/",
    "journals/",
    "notes/",
    "docs/",
    "assets/",
    "finance/",
    "lifelog/",
    "archive/",
    "backup/",
    "backups/",
    "rss/",
    "blog/",
    "benchmark/",
    "agent/",
    "code/",
    "module/",
    "ui/",
    "scripts/",
    "skill/",
    ".agents/",
    ".agents-user/",
    ".agents-view/",
    ".vscode/",
    ".git/",
    "dev-release/",
    "tag-rename/",
    "usage-transcripts/",
    "bakeoff/",
)
INCLUDED_ROOT_FILES = {"dev-worktrees.json"}
INCLUDED_TOP_LEVEL_NAMES = {prefix.rstrip("/") for prefix in INCLUDED_PREFIXES}

EXCLUDED_CACHE_DIR_NAMES = {
    ".venv",
    "node_modules",
    "__pycache__",
    ".aws-sam",
    ".next",
    "dist",
    "build",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".cache",
}
EXCLUDED_ROOT_PREFIXES = (
    "tmp/",
    ".cache/",
    "cache/",
    "benchmark/runs/",
    "bakeoff/tmp/",
)
EXCLUDED_EXACT = {"out2.tmp"}
SQLITE_SUFFIXES = (".sqlite", ".sqlite3", ".db")

BINDABLE_CATEGORIES = {"sensitive", "historical", "excluded", "other"}


def normalize_rel(rel: str) -> str:
    """Return a safe workspace-relative POSIX path (no leading/trailing slash)."""
    if rel is None:
        raise ValueError("path is required")
    text = str(rel).replace("\\", "/")
    if text.startswith("/"):
        raise ValueError(f"absolute path is not workspace-relative: {rel!r}")
    while text.startswith("./"):
        text = text[2:]
    text = text.rstrip("/")
    if not text:
        return ""
    norm = posixpath.normpath(text)
    if norm in (".", ""):
        return ""
    if norm == ".." or norm.startswith("../"):
        raise ValueError(f"path escapes workspace root: {rel!r}")
    return norm


def _under_prefix(rel: str, prefix: str) -> bool:
    bare = prefix.rstrip("/")
    return rel == bare or rel.startswith(prefix)


def is_reserved(rel: str) -> bool:
    return any(_under_prefix(rel, prefix) for prefix in RESERVED_PREFIXES)


def is_sensitive(rel: str) -> bool:
    if rel in SENSITIVE_EXACT:
        return True
    parts = rel.split("/")
    if parts[-1] in SENSITIVE_NAMES:
        return True
    if any(part in {".credentials", ".secrets", ".cloudflare"} for part in parts):
        return True
    return any(_under_prefix(rel, prefix) for prefix in SENSITIVE_PREFIXES)


def is_historical(rel: str) -> bool:
    return any(_under_prefix(rel, prefix) for prefix in HISTORICAL_PREFIXES)


def is_sqlite_path(rel: str) -> bool:
    name = posixpath.basename(rel)
    for suffix in SQLITE_SUFFIXES:
        if name.endswith(suffix):
            return True
        if any(name.endswith(suffix + tail) for tail in ("-wal", "-shm", "-journal")):
            return True
    return False


def is_bind_excluded(rel: str) -> bool:
    """Local-EBS-only paths: caches/builds/live SQLite/secrets (proposal table row 2)."""
    parts = rel.split("/")
    for part in parts:
        if part in EXCLUDED_CACHE_DIR_NAMES:
            return True
        if part.endswith(".egg-info"):
            return True
    if rel in EXCLUDED_EXACT:
        return True
    if any(_under_prefix(rel, prefix) for prefix in EXCLUDED_ROOT_PREFIXES):
        return True
    if is_sqlite_path(rel):
        return True
    name = parts[-1]
    if name.endswith(".pyc"):
        return True
    return False


def is_included(rel: str, is_dir: bool = False) -> bool:
    parts = rel.split("/")
    if len(parts) == 1:
        if is_dir and rel in INCLUDED_TOP_LEVEL_NAMES:
            return True
        if not is_dir and (rel in INCLUDED_ROOT_FILES or rel.endswith(".md")):
            return True
        return False
    top = parts[0]
    prefix = top + "/"
    return prefix in INCLUDED_PREFIXES


def classify_path(rel: str, is_dir: bool = False) -> str:
    """Classify a workspace-relative path into one selection category."""
    norm = normalize_rel(rel)
    if not norm:
        return "other"
    if is_reserved(norm):
        return "reserved"
    if is_sensitive(norm):
        return "sensitive"
    if is_historical(norm):
        return "historical"
    if is_bind_excluded(norm):
        return "excluded"
    if is_included(norm, is_dir=is_dir):
        return "included"
    return "other"


def is_bindable_category(category: str) -> bool:
    return category in BINDABLE_CATEGORIES
