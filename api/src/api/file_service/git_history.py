"""Repository-aware GitHub History URL resolution (todo 5087).

Port of y-module ``file/api.py::_HISTORY_RESOLVE_SCRIPT``: resolve the git
worktree containing the viewed file, its GitHub remote and a remote-backed ref
that contains the path, then build the commits URL. Anything unresolvable is an
expected null result, never an API error.
"""

from __future__ import annotations

import os
import re
import subprocess
from typing import Optional
from urllib.parse import quote

_GITHUB_REMOTE_PATTERN = re.compile(
    r"^(?:https?://|git@|ssh://git@)(?:www\.)?github\.com[:/]+([^/]+)/([^/]+?)(?:\.git)?$",
    re.IGNORECASE,
)


def _run_git(args: list[str], cwd: Optional[str] = None) -> Optional[str]:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            text=True,
            capture_output=True,
            check=False,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def _parse_github_remote(url: Optional[str]) -> Optional[tuple[str, str]]:
    if not url:
        return None
    value = url.strip()
    if value.endswith(".git"):
        value = value[:-4]
    match = _GITHUB_REMOTE_PATTERN.match(value)
    if not match:
        return None
    owner, repo = match.group(1), match.group(2)
    if not owner or not repo or "/" in owner or "/" in repo:
        return None
    return owner, repo


def resolve_history_url(candidate: str) -> Optional[str]:
    """Return the GitHub commits URL for a normalized candidate path, or None."""
    if not candidate or "\0" in candidate:
        return None
    parent = os.path.dirname(candidate) or os.getcwd()
    if not os.path.lexists(candidate):
        return None

    toplevel = _run_git(["rev-parse", "--show-toplevel"], cwd=parent)
    if not toplevel:
        return None
    toplevel = os.path.normpath(toplevel)

    try:
        inside = os.path.commonpath([toplevel, candidate]) == toplevel
    except ValueError:
        inside = False
    if not inside:
        return None

    rel_path = os.path.relpath(candidate, toplevel)
    if rel_path in (".", "") or rel_path.startswith(".." + os.sep) or rel_path == "..":
        return None
    rel_posix = rel_path.replace(os.sep, "/")

    listed = _run_git(["ls-files", "--error-unmatch", "--", rel_posix], cwd=toplevel)
    if listed is None:
        return None

    branch = _run_git(["symbolic-ref", "--quiet", "--short", "HEAD"], cwd=toplevel) or ""
    upstream = (
        _run_git(["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"], cwd=toplevel)
        or ""
    )

    remotes: list[str] = []
    remote_out = _run_git(["remote"], cwd=toplevel) or ""
    for line in remote_out.splitlines():
        name = line.strip()
        if name:
            remotes.append(name)

    selected_remote: Optional[str] = None
    github: Optional[tuple[str, str]] = None

    def try_github_remote(name: str) -> None:
        nonlocal selected_remote, github
        if selected_remote is not None or name not in remotes:
            return
        parsed = _parse_github_remote(_run_git(["remote", "get-url", name], cwd=toplevel))
        if parsed:
            selected_remote = name
            github = parsed

    if upstream and "/" in upstream:
        try_github_remote(upstream.split("/", 1)[0])
    try_github_remote("origin")
    for name in remotes:
        try_github_remote(name)
    if selected_remote is None or github is None:
        return None
    owner, repo = github

    def path_in_remote_ref(ref_name: str) -> bool:
        if not ref_name:
            return False
        return (
            _run_git(
                ["cat-file", "-e", f"{selected_remote}/{ref_name}:{rel_posix}"],
                cwd=toplevel,
            )
            is not None
        )

    ref: Optional[str] = None
    if upstream and upstream.startswith(selected_remote + "/"):
        candidate_ref = upstream[len(selected_remote) + 1 :]
        if path_in_remote_ref(candidate_ref):
            ref = candidate_ref
    if not ref:
        default = (
            _run_git(
                ["symbolic-ref", "--quiet", f"refs/remotes/{selected_remote}/HEAD"],
                cwd=toplevel,
            )
            or ""
        )
        prefix = f"refs/remotes/{selected_remote}/"
        if default.startswith(prefix):
            candidate_ref = default[len(prefix) :]
            if path_in_remote_ref(candidate_ref):
                ref = candidate_ref
    if not ref and branch:
        tracking = _run_git(
            ["rev-parse", "--verify", "--quiet", f"refs/remotes/{selected_remote}/{branch}"],
            cwd=toplevel,
        )
        if tracking is not None and path_in_remote_ref(branch):
            ref = branch
    if not ref:
        return None

    encoded_ref = quote(ref, safe="/")
    encoded_path = quote(rel_posix, safe="/")
    return f"https://github.com/{owner}/{repo}/commits/{encoded_ref}/{encoded_path}"
