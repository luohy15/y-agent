"""Initial file-mirror backfill for the configured md/notes roots (todo 5069).

Invoked manually as a worker action; the first catch-up scans pages, journals
and notes against an empty node-local checkpoint and uploads every file into
``files-v/`` with a ``files-p/`` pointer. Subsequent idle-stop sweeps only track
changes.
"""

import os
import time

from loguru import logger

from agent import file_mirror
from storage.repository import vm_config as vm_repo
from storage.service import vm_config as vm_service


def handle_file_mirror_backfill(event):
    event = event or {}
    bucket = os.environ.get("Y_AGENT_S3_BUCKET", "").strip()
    if not bucket:
        return {"ok": False, "error": "Y_AGENT_S3_BUCKET unset"}
    s3 = file_mirror.s3_client()
    requested = event.get("user_id")
    user_ids = [int(requested)] if requested is not None else vm_repo.list_user_ids_with_config("default")
    results = {}
    for user_id in user_ids:
        config = vm_service.get_config(int(user_id), "default")
        if config is None:
            results[str(user_id)] = {"ok": False, "error": "missing_default_node"}
            continue
        if not config.api_token or not config.ec2_instance_id or not config.ec2_region:
            results[str(user_id)] = {"ok": False, "error": "not_ec2_default_node"}
            continue
        workspace_home = file_mirror.default_workspace_home()
        timeout_seconds = float(event.get("timeout_seconds") or file_mirror.BACKFILL_TIMEOUT_SECONDS)
        runner = file_mirror.VmPoolRunner(config, wake=True)
        started = time.monotonic()
        try:
            result = file_mirror.catch_up_mirror(
                runner,
                s3,
                bucket,
                owner_id=int(user_id),
                vm_name="default",
                workspace_home=workspace_home,
                state_dir=file_mirror.default_state_dir(),
                timeout=timeout_seconds,
            )
            results[str(user_id)] = {
                **result,
                "elapsed_ms": round((time.monotonic() - started) * 1000.0, 1),
            }
        except Exception as exc:
            logger.warning("file mirror backfill failed user_id={}: {}", user_id, exc)
            results[str(user_id)] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        finally:
            try:
                runner.close()
            except Exception:
                pass
    return {
        "ok": all(bool(item.get("ok")) for item in results.values()) if results else True,
        "users": results,
    }
