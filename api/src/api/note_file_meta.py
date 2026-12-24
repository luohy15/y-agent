"""Read-time file metadata for todo-associated paths (todo 4778).

One batch ``stat`` per payload on the owner's default node. Only non-Markdown
rows are enriched: a ``.md`` note keeps its existing payload byte-for-byte.
Failures never raise, so a slow or unreachable node cannot break the payload:
a failed path degrades that row to ``exists=None`` + ``unavailable=True``, and
a failed batch does the same for every enriched row.

Row shape (files and directories share one model; the design's 单行 payload)::

    kind         "file" | "dir" | None (unknown)
    exists       bool | None (unknown)
    size_bytes   file: own size; dir: sum of direct child file sizes
    mtime        integer milliseconds
    unavailable  True only when the stat could not be attempted
    file_count / dir_count / truncated / entries   directory rows only

``entries`` lists direct children, name-ascending, at most ``ENTRY_LIMIT``.
Counting stops at ``COUNT_LIMIT`` and then also sets ``truncated``.
"""

import json

from agent.vm_command import run_vm_command

STAT_TIMEOUT = 10
ENTRY_LIMIT = 50
COUNT_LIMIT = 5000

# One script for the whole payload: stat every key, then scan direct children
# of directories. Runs on the owner's node with the node work dir (= the
# agent home) as cwd; keys outside the home are omitted so the caller degrades
# that row instead of exposing metadata for arbitrary paths.
_SCRIPT = r'''
import json, os, stat as stat_mod, sys

home = os.path.abspath(os.environ.get("Y_AGENT_HOME") or os.getcwd())
home_real = os.path.realpath(home)
entry_limit = 50
count_limit = 5000


def inside(path):
    real = os.path.realpath(path)
    return real == home_real or real.startswith(home_real + os.sep)


def meta(abs_path, key):
    try:
        st = os.stat(abs_path)
    except OSError:
        return {"kind": None, "exists": False, "size_bytes": None, "mtime": None}
    is_dir = stat_mod.S_ISDIR(st.st_mode)
    result = {
        "kind": "dir" if is_dir else "file",
        "exists": True,
        "size_bytes": 0 if is_dir else st.st_size,
        "mtime": int(st.st_mtime * 1000),
    }
    if not is_dir:
        return result

    files = 0
    dirs = 0
    size = 0
    found = []
    capped = False
    try:
        with os.scandir(abs_path) as it:
            for entry in it:
                if files + dirs >= count_limit:
                    capped = True
                    break
                try:
                    if entry.is_dir(follow_symlinks=False):
                        dirs += 1
                        found.append((entry.name, "dir", 0, entry.stat(follow_symlinks=False).st_mtime))
                    else:
                        st_child = entry.stat(follow_symlinks=False)
                        files += 1
                        size += st_child.st_size
                        found.append((entry.name, "file", st_child.st_size, st_child.st_mtime))
                except OSError:
                    continue
    except OSError:
        pass

    found.sort(key=lambda item: item[0])
    entries = [
        {
            "path": key.rstrip("/") + "/" + name,
            "name": name,
            "kind": kind,
            "size_bytes": child_size,
            "mtime": int(child_mtime * 1000),
        }
        for name, kind, child_size, child_mtime in found[:entry_limit]
    ]
    result.update({
        "file_count": files,
        "dir_count": dirs,
        "size_bytes": size,
        "truncated": capped or len(found) > entry_limit,
        "entries": entries,
    })
    return result


keys = json.load(sys.stdin)
result = {}
for key in keys:
    if not isinstance(key, str) or not key:
        continue
    abs_path = key if os.path.isabs(key) else os.path.join(home, key)
    if not inside(abs_path):
        continue
    try:
        result[key] = meta(abs_path, key)
    except Exception:
        continue
sys.stdout.write(json.dumps(result))
'''


def is_markdown(content_key) -> bool:
    """Markdown rows are never enriched (their payload stays unchanged)."""
    return isinstance(content_key, str) and content_key.lower().endswith(".md")


async def note_file_exists(user_id: int, content_key: str) -> bool:
    """True when content_key is an existing regular file on the owner's node."""
    try:
        metas = await batch_note_meta(user_id, [content_key])
    except Exception:
        return False
    meta = metas.get(content_key)
    return bool(meta and meta.get("exists") and meta.get("kind") == "file")


async def batch_note_meta(user_id: int, keys) -> dict:
    """Stat every key in one node round-trip; returns ``{content_key: meta}``.

    A key the node could not report (missing, outside the home, unreadable) is
    absent from the result. Raises only when the whole batch failed, so the
    caller can mark every enriched row unavailable.
    """
    unique = list(dict.fromkeys(key for key in keys if isinstance(key, str) and key))
    if not unique:
        return {}
    text = await run_vm_command(
        user_id,
        ["python3", "-c", _SCRIPT],
        stdin=json.dumps(unique),
        timeout=STAT_TIMEOUT,
        wake=False,
    )
    payload = json.loads(text) if text.strip() else {}
    if not isinstance(payload, dict):
        raise ValueError("unexpected note meta payload")
    return {
        key: meta
        for key, meta in payload.items()
        if isinstance(meta, dict) and isinstance(meta.get("exists"), bool)
    }


async def directory_keys(user_id: int, keys) -> set:
    """Keys that currently resolve to a directory on the owner's node.

    Share guards use this to keep directories out of snapshots and public
    payloads. Advisory: a failed batch returns an empty set, so a node blip
    keeps the existing share behavior instead of blocking the request.
    """
    unique = [key for key in keys if isinstance(key, str) and key]
    if not unique:
        return set()
    try:
        metas = await batch_note_meta(user_id, unique)
    except Exception:
        return set()
    return {key for key, meta in metas.items() if meta.get("kind") == "dir"}


async def ensure_not_directory(
    user_id: int,
    content_key,
    *,
    status_code: int = 422,
    detail: str = "Note content is a directory",
) -> None:
    """Reject a shared path that currently resolves to a directory.

    Share creation uses the 422 default; a public read route passes 404 so it
    does not reveal what the path actually is. Advisory like
    ``directory_keys``: an unreachable node keeps the pre-4778 behavior.
    """
    from fastapi import HTTPException

    if not content_key:
        return
    if content_key in await directory_keys(user_id, [content_key]):
        raise HTTPException(status_code=status_code, detail=detail)


def without_directories(rows, dir_keys):
    """Drop note rows whose ``content_key`` is a directory; others pass through.

    ``all`` expansions and the public payload both drop directories instead of
    failing, because neither is a closed allowlist the caller typed out. Chat
    and link rows carry no ``content_key`` and are never dropped.
    """
    return [row for row in rows if row.get("content_key") not in dir_keys]


async def drop_directory_notes(user_id: int, items) -> list:
    """Drop the note items of a share selection that resolve to a directory.

    Only an ``all`` expansion uses this: one directory among every related note
    must not fail the whole share. An explicitly named note stays a 422.
    """
    dirs = await directory_keys(
        user_id, [item["content_key"] for item in items if item["kind"] == "note"],
    )
    return without_directories(items, dirs)


async def attach_note_file_meta(user_id: int, notes) -> None:
    """Add read-time metadata to the non-Markdown rows of ``notes`` in place."""
    targets = [note for note in notes if not is_markdown(note.get("content_key"))]
    if not targets:
        return
    try:
        metas = await batch_note_meta(user_id, [note.get("content_key") for note in targets])
    except Exception:
        metas = {}
    for note in targets:
        meta = metas.get(note.get("content_key"))
        if meta is None:
            note.update({
                "kind": None,
                "exists": None,
                "size_bytes": None,
                "mtime": None,
                "unavailable": True,
            })
        else:
            note.update(meta)
