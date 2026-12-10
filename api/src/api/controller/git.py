from fastapi import APIRouter, Query, Request

from agent.tools.errors import CommandError
from agent.vm_command import run_vm_command as _exec

router = APIRouter(prefix="/git")


def _get_user_id(request: Request) -> int:
    return request.state.user_id


@router.get("/status")
async def git_status(request: Request, vm_name: str = Query(None), work_dir: str = Query(None)):
    user_id = _get_user_id(request)
    output = await _exec(user_id, ["git", "status", "--porcelain"], vm_name=vm_name, work_dir=work_dir)
    files = []
    for line in output.strip().splitlines():
        if not line or len(line) < 3:
            continue
        # Porcelain format: XY<space>path, but _exec may strip leading spaces
        # so split on first space to reliably extract path
        status_part = line[:2]
        rest = line[2:].lstrip(" ")
        status = status_part.strip()
        if not status or not rest:
            continue
        # Handle renames: "R  old -> new"
        if " -> " in rest:
            rest = rest.split(" -> ")[-1]
        # Expand untracked directories into individual files
        if status == "??" and rest.endswith("/"):
            try:
                dir_files = await _exec(
                    user_id, ["find", rest, "-type", "f"],
                    vm_name=vm_name, work_dir=work_dir
                )
                for f in dir_files.strip().splitlines():
                    f = f.strip()
                    if f:
                        files.append({"status": status, "path": f})
            except Exception:
                files.append({"status": status, "path": rest})
        else:
            files.append({"status": status, "path": rest})
    return {"files": files}


async def _worktree_ready(user_id: int, vm_name, work_dir) -> bool:
    """Whether `work_dir` is still inside a git worktree (todo 4701)."""
    try:
        output = await _exec(
            user_id, ["git", "rev-parse", "--is-inside-work-tree"],
            vm_name=vm_name, work_dir=work_dir, check=True,
        )
    except (CommandError, OSError):
        return False
    return output.strip() == "true"


async def _file_missing(user_id: int, path: str, vm_name, work_dir) -> bool:
    """Whether `path` no longer exists in the worktree (todo 4701)."""
    try:
        await _exec(
            user_id, ["test", "-f", path],
            vm_name=vm_name, work_dir=work_dir, check=True,
        )
    except (CommandError, OSError):
        return True
    return False


@router.get("/diff")
async def git_diff(request: Request, path: str = Query(...), vm_name: str = Query(None), work_dir: str = Query(None)):
    user_id = _get_user_id(request)
    # `available`/`reason` let a restored diff tab say "this diff is gone"
    # instead of rendering an empty patch or an unknown tab (todo 4701).
    if not await _worktree_ready(user_id, vm_name, work_dir):
        return {"path": path, "diff": "", "available": False, "reason": "worktree"}
    # Try staged diff first, fall back to unstaged, then show new file
    diff = await _exec(user_id, ["git", "diff", "-U99999", "--cached", "--", path], vm_name=vm_name, work_dir=work_dir)
    if not diff.strip():
        diff = await _exec(user_id, ["git", "diff", "-U99999", "--", path], vm_name=vm_name, work_dir=work_dir)
    if not diff.strip():
        if await _file_missing(user_id, path, vm_name, work_dir):
            return {"path": path, "diff": "", "available": False, "reason": "missing"}
        # Untracked file — show full content as added
        content = await _exec(user_id, ["cat", path], vm_name=vm_name, work_dir=work_dir)
        lines = content.split("\n")
        diff = f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n"
        diff += "\n".join(f"+{line}" for line in lines)
    return {"path": path, "diff": diff, "available": True, "reason": None if diff.strip() else "no_changes"}


@router.post("/discard")
async def git_discard(request: Request, path: str = Query(...), vm_name: str = Query(None), work_dir: str = Query(None)):
    user_id = _get_user_id(request)
    # Check if the file is untracked
    output = await _exec(user_id, ["git", "status", "--porcelain", "--", path], vm_name=vm_name, work_dir=work_dir)
    status = output.strip()[:2] if output.strip() else ""
    if status.strip() == "??":
        # Untracked file — remove it
        await _exec(user_id, ["rm", "-f", path], vm_name=vm_name, work_dir=work_dir)
    else:
        # Tracked file — restore it
        await _exec(user_id, ["git", "checkout", "--", path], vm_name=vm_name, work_dir=work_dir)
        # Also unstage if staged
        await _exec(user_id, ["git", "reset", "HEAD", "--", path], vm_name=vm_name, work_dir=work_dir)
    return {"ok": True}
