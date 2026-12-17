"""Read and format the node's published agent kernel version (todo 4851).

The version is never a repository constant: every launch reads the node's
own ``VERSION`` and ``CHANGELOG.md`` and validates them with the publisher's
own rules, so a missing, malformed or mismatched kernel injects nothing.
"""

import posixpath
from typing import Optional

from loguru import logger

from agent.agents_publish import (
    CHANGELOG_FILE,
    VERSION_FILE,
    read_version,
    validate_changelog,
)

KERNEL_VERSION_PREFIX = "[y-agent] Kernel version: "


def kernel_version_prefix(version: Optional[str]) -> str:
    """One launch-prompt line naming the validated kernel version, else empty."""
    if not version:
        return ""
    return f"{KERNEL_VERSION_PREFIX}{version}"


def read_kernel_version(client, root: Optional[str]) -> Optional[str]:
    """Return the validated kernel version under ``root`` on the node, else None.

    Reads ``VERSION`` and ``CHANGELOG.md`` over SFTP and reuses
    ``agents_publish`` validation. Any read or validation failure is logged
    and yields None so the launch omits the version instead of guessing.
    """
    if not root:
        return None
    try:
        version_path = posixpath.join(root, VERSION_FILE)
        changelog_path = posixpath.join(root, CHANGELOG_FILE)
        sftp = client.open_sftp()
        try:
            with sftp.open(version_path, "rb") as handle:
                version_data = handle.read()
            with sftp.open(changelog_path, "rb") as handle:
                changelog_data = handle.read()
        finally:
            sftp.close()
        version = read_version(version_data)
        validate_changelog(changelog_data, version)
        return version
    except Exception as exc:
        logger.warning("kernel version unavailable under {}: {}", root, exc)
        return None
