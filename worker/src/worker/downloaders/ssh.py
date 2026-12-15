"""SSH downloader: run `y link fetch --json <url>` on the user's VM and return markdown."""

import json
import os

from loguru import logger

from agent.config import resolve_vm_config
from agent.vm_command import execute_vm_command

BILIBILI_FETCH_MIN_TIMEOUT = 150


def _is_bilibili_url(url: str) -> bool:
    return "bilibili.com" in (url or "").lower()


def _pipeline_captions_enabled() -> bool:
    """Batch YouTube caption grant: off unless `RSS_YOUTUBE_CAPTIONS` is truthy.

    The RSS pipeline fetches every new YouTube item automatically, so captions
    stay off (one paid Oxylabs POST per video) until the explicit batch grant
    sets the flag for the deployment.
    """
    return (os.environ.get("RSS_YOUTUBE_CAPTIONS") or "").strip().lower() in ("1", "true", "yes", "on")


def _parse_fetch_output(output: str, method_used: str) -> dict:
    result = json.loads(output.strip())
    status = result.get("status", "failed")
    return {
        "status": "done" if status == "done" else "failed",
        "title": result.get("title") or None,
        "content": result.get("content"),
        "path": result.get("path"),
        "method_used": method_used,
        "error": result.get("error") if status != "done" else None,
        "error_code": result.get("error_code") if status != "done" else None,
    }


async def write_markdown(user_id: int, url: str, markdown: str, link_id: str, timeout: int = 300) -> dict:
    """Write caller-supplied markdown via `y link fetch --markdown-stdin` on the VM."""
    try:
        vm_config = resolve_vm_config(user_id)
        cmd = ["y", "link", "fetch", "--json", "--link-id", link_id, "--markdown-stdin", url]
        output = await execute_vm_command(vm_config, cmd, stdin=markdown, timeout=timeout)
        logger.info("ssh y link fetch --markdown-stdin output (truncated): {}", output[:200])
        return _parse_fetch_output(output, "feed")
    except Exception as e:
        logger.exception("ssh markdown write failed: {}", e)
        return {
            "status": "failed",
            "title": None,
            "content": None,
            "method_used": "feed",
            "error": str(e),
            "error_code": None,
        }


async def download(user_id: int, url: str, timeout: int = 300, link_id: str | None = None, activity_id: str | None = None) -> dict:
    """Run `y link fetch --json <url>` via SSH on the user's VM; return content in memory."""
    try:
        vm_config = resolve_vm_config(user_id)
        cmd = ["y", "link", "fetch", "--json"]
        if _is_bilibili_url(url):
            cmd.append("--cookies-from-mac")
            timeout = max(timeout, BILIBILI_FETCH_MIN_TIMEOUT)
        if not _pipeline_captions_enabled():
            cmd.append("--no-captions")
        if link_id:
            cmd.extend(["--link-id", link_id])
        if activity_id:
            cmd.extend(["--activity-id", activity_id])
        cmd.append(url)
        output = await execute_vm_command(vm_config, cmd, timeout=timeout)
        logger.info("ssh y link fetch output (truncated): {}", output[:200])
        return _parse_fetch_output(output, "ssh")
    except Exception as e:
        logger.exception("ssh download failed: {}", e)
        return {
            "status": "failed",
            "title": None,
            "content": None,
            "method_used": "ssh",
            "error": str(e),
            "error_code": None,
        }
