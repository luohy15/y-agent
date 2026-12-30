"""Persistent control-plane detached-process monitor (todo 5105).

Runs the existing monitor loop under a stable lease owner (the EC2 instance id).
A newly deployed slot starts in standby: it prewarms imports, writes its ready
marker, and does not touch DynamoDB leases while the previous slot is active.
The deploy script stops the old slot first; only after that unit is inactive does
it signal this process (SIGUSR1) to enter the monitor loop. A slot that is
already recorded in ``/opt/y-agent/ACTIVE_SLOT`` activates on startup or while
waiting in standby, so reboot and systemd ``Restart=always`` recover the active
slot without a deploy signal; inactive slots still wait for the signal. SIGTERM
cancels tail tasks, closes the SSH pool, keeps the DynamoDB leases, and exits so
the next process with the same owner id can resume from the persisted
offsets/ledger.
"""

import asyncio
import contextlib
import importlib
import os
import signal
import socket
import urllib.request
from pathlib import Path

from loguru import logger

from scripts.control_plane import runtime_dir, write_runtime_marker

ACTIVE_SLOT_FILE = Path("/opt/y-agent/ACTIVE_SLOT")
_ACTIVE_SLOT_POLL_SECONDS = 2.0

_PREWARM_MODULES = (
    "agent.ssh_pool",
    "worker.monitor",
    "worker.runner",
    "storage.service.chat",
    "storage.service.vm_config",
)


def _monitor_owner_id() -> str:
    """Stable monitor lease owner id for this control-plane instance."""
    override = (os.environ.get("Y_AGENT_CONTROL_PLANE_ID") or "").strip()
    if override:
        return override
    try:
        token_request = urllib.request.Request(
            "http://169.254.169.254/latest/api/token",
            method="PUT",
            headers={"X-aws-ec2-metadata-token-ttl-seconds": "60"},
        )
        with urllib.request.urlopen(token_request, timeout=1) as response:
            token = response.read().decode("utf-8").strip()
        metadata_request = urllib.request.Request(
            "http://169.254.169.254/latest/meta-data/instance-id",
            headers={"X-aws-ec2-metadata-token": token},
        )
        with urllib.request.urlopen(metadata_request, timeout=1) as response:
            instance_id = response.read().decode("utf-8").strip()
        if instance_id:
            return instance_id
    except Exception:
        pass
    return socket.gethostname() or f"control-plane-{os.getpid()}"


def _prewarm() -> None:
    for module_name in _PREWARM_MODULES:
        importlib.import_module(module_name)


def _install_signal_handlers(
    loop: asyncio.AbstractEventLoop,
    stop_event: asyncio.Event,
    activate_event: asyncio.Event,
) -> None:
    try:
        loop.add_signal_handler(signal.SIGTERM, stop_event.set)
        loop.add_signal_handler(signal.SIGINT, stop_event.set)
        loop.add_signal_handler(signal.SIGUSR1, activate_event.set)
    except (NotImplementedError, RuntimeError):
        pass


def _is_active_slot() -> bool:
    slot = (os.environ.get("Y_AGENT_SLOT") or "").strip()
    if not slot:
        return False
    try:
        active_slot = ACTIVE_SLOT_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return False
    return active_slot == slot


async def _wait_for_activation(
    stop_event: asyncio.Event, activate_event: asyncio.Event
) -> bool:
    while not stop_event.is_set():
        if activate_event.is_set() or _is_active_slot():
            return True
        stop_wait = asyncio.create_task(stop_event.wait())
        activate_wait = asyncio.create_task(activate_event.wait())
        await asyncio.wait(
            {stop_wait, activate_wait},
            timeout=_ACTIVE_SLOT_POLL_SECONDS,
            return_when=asyncio.FIRST_COMPLETED,
        )
        for pending in (stop_wait, activate_wait):
            if not pending.done():
                pending.cancel()
        await asyncio.gather(stop_wait, activate_wait, return_exceptions=True)
    return False


async def _wait_or_stop(stop_event: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=seconds)
    except asyncio.TimeoutError:
        pass


async def _monitor_supervisor(owner_id: str, stop_event: asyncio.Event) -> None:
    from worker.monitor import _monitor_loop

    while not stop_event.is_set():
        loop_task = asyncio.create_task(
            _monitor_loop(deadline_at=None, owner_id=owner_id)
        )
        stop_task = asyncio.create_task(stop_event.wait())
        done, _ = await asyncio.wait(
            {loop_task, stop_task}, return_when=asyncio.FIRST_COMPLETED
        )
        if stop_task in done:
            loop_task.cancel()
            await asyncio.gather(loop_task, return_exceptions=True)
            return
        stop_task.cancel()
        await asyncio.gather(stop_task, return_exceptions=True)
        try:
            await loop_task
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception(
                "[control-plane-monitor] monitor loop failed; restarting error={}",
                type(exc).__name__,
            )
            await _wait_or_stop(stop_event, 5)


async def _main_async() -> None:
    stop_event = asyncio.Event()
    activate_event = asyncio.Event()
    _install_signal_handlers(
        asyncio.get_running_loop(), stop_event, activate_event
    )

    markers = runtime_dir("monitor")
    for name in ("ready", "active"):
        with contextlib.suppress(OSError):
            (markers / name).unlink()
    owner_id = _monitor_owner_id()
    _prewarm()
    write_runtime_marker("monitor", "ready")
    logger.info("[control-plane-monitor] standby ready owner_id={}", owner_id)

    if not await _wait_for_activation(stop_event, activate_event):
        with contextlib.suppress(OSError):
            (markers / "ready").unlink()
        logger.info("[control-plane-monitor] stopped while in standby")
        return

    write_runtime_marker("monitor", "active")
    logger.info("[control-plane-monitor] active owner_id={}", owner_id)
    try:
        await _monitor_supervisor(owner_id, stop_event)
    finally:
        for name in ("ready", "active"):
            with contextlib.suppress(OSError):
                (markers / name).unlink()
        logger.info(
            "[control-plane-monitor] stopped; leases preserved owner_id={}",
            owner_id,
        )


def main() -> None:
    asyncio.run(_main_async())


if __name__ == "__main__":
    main()
