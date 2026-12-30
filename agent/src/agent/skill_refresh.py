"""Detect SKILL.md changes on the node and build the next-turn reload prompt (todo 5222).

The node's combined view carries one directory per active skill. A launch
hashes ``<view>/skills/<skill>/SKILL.md`` over SFTP and compares it with the
hash recorded on the chat after its last successful launch. A fresh session
only records the hash; a resumed session whose hash is missing or stale gets
one instruction prepended to its prompt naming the canonical skill and the
absolute SKILL.md path. A missing or unreadable file skips the check and
keeps the recorded hash.
"""

import hashlib
import posixpath
from dataclasses import dataclass
from typing import Optional

from loguru import logger

SKILL_FILE_NAME = "SKILL.md"


@dataclass(frozen=True)
class SkillLaunchDecision:
    """Outcome of one pre-launch skill check.

    ``action`` is ``none`` (no skill), ``missing`` (SKILL.md unreadable),
    ``fresh`` (new session), ``unchanged`` (same hash) or ``reload``
    (resumed session with an empty or stale hash). ``sha`` is the hash to
    record after a successful launch, or None when nothing should change.
    ``instruction`` is the prefix to prepend before the user prompt, if any.
    """

    action: str
    skill: Optional[str] = None
    path: Optional[str] = None
    sha: Optional[str] = None
    instruction: Optional[str] = None


def skill_path(view_root: str, skill: str) -> str:
    """Absolute SKILL.md path in the node's combined agents view."""
    return posixpath.join(view_root, "skills", skill, SKILL_FILE_NAME)


def skill_sha(data: bytes) -> str:
    """Byte hash of a SKILL.md body (references are not part of it)."""
    return hashlib.sha256(data).hexdigest()


def read_skill_sha(client, path: str) -> Optional[str]:
    """Hash one SKILL.md over SFTP, or None on any read failure."""
    try:
        sftp = client.open_sftp()
        try:
            with sftp.open(path, "rb") as handle:
                return skill_sha(handle.read())
        finally:
            sftp.close()
    except Exception as exc:
        logger.warning("skill refresh: cannot read {}: {}", path, exc)
        return None


def reload_instruction(skill: str, path: str) -> str:
    """Instruction telling a resumed session to replace its loaded skill body."""
    return (
        f"IMPORTANT: The skill '{skill}' has changed since you loaded it. "
        f"Before doing anything else, reload it with the skill tool or read "
        f"{path} and follow the latest version, superseding the previously loaded one."
    )


def decide_launch(
    skill: Optional[str],
    path: Optional[str],
    loaded_sha: Optional[str],
    current_sha: Optional[str],
    resume: bool,
) -> SkillLaunchDecision:
    """Decide what a launch does with the skill hash and the prompt."""
    if not skill:
        return SkillLaunchDecision(action="none")
    if not current_sha:
        return SkillLaunchDecision(action="missing", skill=skill, path=path)
    if not resume:
        return SkillLaunchDecision(action="fresh", skill=skill, path=path, sha=current_sha)
    if loaded_sha == current_sha:
        return SkillLaunchDecision(
            action="unchanged", skill=skill, path=path, sha=current_sha,
        )
    instruction = reload_instruction(skill, path) if path else None
    return SkillLaunchDecision(
        action="reload",
        skill=skill,
        path=path,
        sha=current_sha,
        instruction=instruction,
    )
