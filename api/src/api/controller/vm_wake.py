"""Lightweight default-node wake endpoint (todo 5087).

``POST /api/vm/wake`` only resolves the authenticated user's default node and
drives the existing non-blocking stop-lock/start path; it never serves file
bytes and never starts another user's or non-default node.
"""

import asyncio

from fastapi import APIRouter, Request
from loguru import logger

from agent.ec2_wake import request_wake_or_probe
from storage.service import vm_config as vm_service

router = APIRouter(prefix="/vm")

WAKE_RETRY_AFTER_SECONDS = 2


@router.post("/wake")
async def wake_vm(request: Request):
    user_id = request.state.user_id
    vm_config = vm_service.get_config(user_id, vm_service.DEFAULT_NODE)
    if vm_config is None or not vm_config.ec2_instance_id or not vm_config.ec2_region:
        return {"status": "not_configured", "retry_after": 0}
    if not vm_config.enabled:
        return {"status": "disabled", "retry_after": 0}
    try:
        ready = await asyncio.to_thread(request_wake_or_probe, vm_config)
    except Exception:
        logger.exception("vm wake probe failed for user_id={}", user_id)
        return {"status": "waking", "retry_after": WAKE_RETRY_AFTER_SECONDS}
    if ready:
        return {"status": "running", "retry_after": 0}
    return {"status": "waking", "retry_after": WAKE_RETRY_AFTER_SECONDS}
