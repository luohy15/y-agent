"""Ensure an EC2 instance is running before SSH, and track last_up."""

import io
import socket
import threading
import time

import boto3
import paramiko
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError
from loguru import logger

from storage.entity.dto import VmConfig
from storage.service import vm_config as vm_service
from storage.repository import pipeline_lock


# If last_up is older than this, assume the VM may be stopped/hibernated.
IDLE_THRESHOLD_SECONDS = 60
STOP_LOCK_SECONDS = 960

# A scheduled `vm_command` routine holds this lock for its whole run so the
# idle-stop sweep never hibernates the node under it. It covers the 180s
# command timeout in storage.service.routine plus one minute of slack.
ROUTINE_LOCK_TTL_SECONDS = 240


class NodeDisabledError(RuntimeError):
    """The node row is disabled for new work; wake and execution refuse it."""


def require_node_enabled(vm_config: VmConfig) -> None:
    """Fail closed for a disabled node before any wake or SSH work.

    Destruction disables the default node before removing resources, so every
    wake/execution path must refuse a disabled row uniformly instead of only
    the API and relay entry points.
    """
    if getattr(vm_config, "enabled", True) is False:
        name = getattr(vm_config, "name", None) or "default"
        raise NodeDisabledError(f"node is disabled: {name}")


def routine_lock_action(vm_config: VmConfig, routine_id: str) -> str:
    """Per-instance routine lock. Idle-stop scans the matching prefix."""
    return f"node-routine:{vm_config.ec2_region}:{vm_config.ec2_instance_id}:{routine_id}"


def routine_lock_prefix(vm_config: VmConfig) -> str:
    return f"node-routine:{vm_config.ec2_region}:{vm_config.ec2_instance_id}:"


# EC2 calls run in a thread their caller cannot cancel (ssh_exec's prelude,
# the usage-limit sweep's sleep-state probe), so the transport carries its own
# bound (todo 3226). botocore defaults to a 60s read timeout with up to five
# attempts; capped here so one EC2 call ends in about half a minute instead of
# several. This bounds a single API call only — how long a *wake* may take is
# unchanged.
_EC2_CLIENT_CONFIG = BotoConfig(
    connect_timeout=5,
    read_timeout=10,
    retries={"max_attempts": 2, "mode": "standard"},
)

# Per-stage connection bound. Readiness retries use a 180s monotonic budget;
# an already-started probe may finish up to its transport timeouts after it.
# The usage-limit sweep checks is_vm_asleep and never reaches this wake path.
_SSH_READY_CONNECT_TIMEOUT_SECONDS = 5


def _ec2_client(region: str, config: BotoConfig = _EC2_CLIENT_CONFIG):
    return boto3.client("ec2", region_name=region, config=config)


# wake="nowait" (todo 3777): one attempt, 1s per stage, so a slow EC2 API reads
# as "waking" instead of holding the caller.
_NOWAIT_EC2_CLIENT_CONFIG = BotoConfig(
    connect_timeout=1,
    read_timeout=1,
    retries={"max_attempts": 1, "mode": "standard"},
)
# Per-stage SSH probe bound for nowait; connect, banner and auth each get this.
_NOWAIT_PROBE_TIMEOUT_SECONDS = 0.7


def _is_stale(last_up: int | None) -> bool:
    """Return True if last_up is None or older than IDLE_THRESHOLD_SECONDS."""
    if not last_up:
        return True
    return (int(time.time()) - last_up) > IDLE_THRESHOLD_SECONDS


def get_instance_state(instance_id: str, region: str, ec2=None) -> str:
    """Read-only EC2 instance state ('running', 'stopped', ...). Never starts
    the instance, unlike _start_and_wait / ensure_vm_running."""
    ec2 = ec2 or _ec2_client(region)
    resp = ec2.describe_instance_status(
        InstanceIds=[instance_id],
        IncludeAllInstances=True,
    )
    statuses = resp.get("InstanceStatuses", [])
    return statuses[0]["InstanceState"]["Name"] if statuses else "unknown"


def is_vm_asleep(vm_config: VmConfig) -> bool:
    """True if the VM has EC2 config and is not currently running. Read-only:
    never wakes the instance, unlike ensure_vm_running. Callers that must not
    trigger a wake (e.g. a polled status read) should check this first and
    skip SSH entirely rather than let ssh_exec's ensure_and_touch_vm wake it."""
    if not vm_config.ec2_instance_id or not vm_config.ec2_region:
        return False
    return get_instance_state(vm_config.ec2_instance_id, vm_config.ec2_region) != "running"


def _start_and_wait(instance_id: str, region: str) -> None:
    """Start an EC2 instance and wait until it's running."""
    ec2 = _ec2_client(region)

    started = False
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        try:
            state = get_instance_state(instance_id, region, ec2)
        except ClientError as exc:
            logger.warning("ec2_wake: describe failed while waiting: {}", exc)
        else:
            if state == "running":
                return
            if state == "stopped" and not started:
                ec2.start_instances(InstanceIds=[instance_id])
                started = True
            if state in ("terminated", "shutting-down"):
                raise RuntimeError(f"ec2_wake: instance entered {state}")
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(1, remaining))
    raise TimeoutError("ec2_wake: instance did not become running within 600s")


def _parse_ssh_target(vm_name: str) -> tuple:
    """Parse 'ssh:user@host:port' or 'ssh:host' into (user, host, port)."""
    raw = vm_name[len("ssh:"):]
    user = None
    port = 22
    if "@" in raw:
        user, raw = raw.split("@", 1)
    if ":" in raw:
        host, port_str = raw.rsplit(":", 1)
        port = int(port_str)
    else:
        host = raw
    return user, host, port


def _wait_for_ssh(vm_config: VmConfig, max_attempts: int = 180, interval: float = 1) -> None:
    """Try connecting via SSH until successful, up to roughly three minutes."""
    user, host, port = _parse_ssh_target(vm_config.vm_name)
    key = paramiko.Ed25519Key.from_private_key(io.StringIO(vm_config.api_token))

    deadline = time.monotonic() + 180
    for attempt in range(1, max_attempts + 1):
        if time.monotonic() >= deadline:
            break
        client = None
        try:
            client = paramiko.SSHClient()
            client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            client.connect(
                host, port=port, username=user, pkey=key,
                timeout=_SSH_READY_CONNECT_TIMEOUT_SECONDS,
                # Without these a host that accepts the TCP connection and then
                # says nothing holds the probe for paramiko's own 15s/30s
                # defaults, per attempt.
                banner_timeout=_SSH_READY_CONNECT_TIMEOUT_SECONDS,
                auth_timeout=_SSH_READY_CONNECT_TIMEOUT_SECONDS,
            )
            logger.info("ec2_wake: SSH ready after {} attempt(s)", attempt)
            return
        except (paramiko.SSHException, socket.error, OSError) as e:
            logger.info("ec2_wake: SSH not ready (attempt {}/{}): {}", attempt, max_attempts, e)
        finally:
            if client is not None:
                client.close()
        remaining = deadline - time.monotonic()
        if attempt < max_attempts and remaining > 0:
            time.sleep(min(interval, remaining))

    raise TimeoutError("ec2_wake: SSH did not become ready within the readiness budget")


def ensure_vm_running(vm_config: VmConfig, user_id: int | None = None) -> bool:
    """If the VM has EC2 config and last_up is stale, wake the instance.

    The throwaway SSH readiness probe still runs on the whole stale branch,
    including already-`running`. EC2 reports running before sshd accepts, and
    callers that connect once with no retry (detach, telegram delivery, images)
    need that gate. Burst cost is cut by single-flighting this prelude, not by
    skipping the probe (todo 3616 C1, review round 1).
    """
    require_node_enabled(vm_config)
    if not vm_config.ec2_instance_id or not vm_config.ec2_region:
        return False

    if not _is_stale(vm_config.last_up):
        return False

    _start_and_wait(vm_config.ec2_instance_id, vm_config.ec2_region)
    if vm_config.vm_name and vm_config.api_token:
        _wait_for_ssh(vm_config)
    return True


def _probe_ssh(vm_config: VmConfig, timeout: float) -> bool:
    """One SSH connect attempt bounded by `timeout` on every stage."""
    user, host, port = _parse_ssh_target(vm_config.vm_name)
    client = None
    try:
        key = paramiko.Ed25519Key.from_private_key(io.StringIO(vm_config.api_token))
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        client.connect(
            host, port=port, username=user, pkey=key,
            timeout=timeout, banner_timeout=timeout, auth_timeout=timeout,
        )
        return True
    except (paramiko.SSHException, socket.error, OSError) as e:
        logger.info("ec2_wake: nowait SSH probe failed: {}", e)
        return False
    finally:
        if client is not None:
            client.close()


def request_wake_or_probe(
    vm_config: VmConfig,
    probe_timeout: float = _NOWAIT_PROBE_TIMEOUT_SECONDS,
    activity: bool = True,
) -> bool:
    """Non-blocking counterpart of ensure_and_touch_vm (todo 3777).

    Returns True when the VM is SSH-ready (last_up touched, or already fresh).
    Returns False when it is waking: a stopped VM gets one synchronous
    start_instances call (no background thread, Lambda freezes after the
    response), a running VM that fails one bounded SSH probe is left to boot,
    and an in-flight blocking prelude is never joined. Never sleeps or waits.
    """
    require_node_enabled(vm_config)
    if not prepare_runtime(vm_config, wait=False, activity=activity):
        return False
    if not (vm_config.vm_name and vm_config.vm_name.startswith("ssh:")):
        return True
    if not vm_config.ec2_instance_id or not vm_config.ec2_region:
        return True
    if not _is_stale(vm_config.last_up):
        return True

    key = _vm_key(vm_config)
    with _FLIGHTS_GUARD:
        confirmed = _CONFIRMED_UP.get(key)
        if confirmed and not _is_stale(confirmed):
            vm_config.last_up = confirmed
            return True
        if key in _FLIGHTS:
            return False

    ec2 = _ec2_client(vm_config.ec2_region, _NOWAIT_EC2_CLIENT_CONFIG)
    try:
        state = get_instance_state(vm_config.ec2_instance_id, vm_config.ec2_region, ec2)
    except (ClientError, BotoCoreError) as exc:
        logger.info("ec2_wake: nowait describe failed, treating as waking: {}", exc)
        return False
    if state != "running":
        logger.info("ec2_wake: {} is {}, starting (nowait)", vm_config.ec2_instance_id, state)
        try:
            ec2.start_instances(InstanceIds=[vm_config.ec2_instance_id])
        except (ClientError, BotoCoreError) as exc:
            # e.g. IncorrectInstanceState while stopping: still waking/retry.
            logger.info("ec2_wake: nowait start_instances refused: {}", exc)
        return False

    if vm_config.api_token and not _probe_ssh(vm_config, probe_timeout):
        return False
    touch_last_up(vm_config)
    return True


def touch_last_up(vm_config: VmConfig) -> None:
    """Update last_up timestamp in the database."""
    if not vm_config.ec2_instance_id or not vm_config.id:
        return
    now = int(time.time())
    vm_service.update_last_up_by_id(vm_config.id, now)
    vm_config.last_up = now


# Process-local single-flight for the stale-last_up prelude (todo 3616 C1).
# Concurrent callers against one VM share one describe, one readiness probe
# and one last_up write. `_CONFIRMED_UP` covers late joiners that miss the
# in-flight window (a burst larger than the ssh-exec pool).
# `clear_prelude_state` drops both so a caller that has just forced last_up
# stale (tests / replay) still takes the prelude.
_FLIGHTS_GUARD = threading.Lock()
_FLIGHTS: dict[str, dict] = {}
_CONFIRMED_UP: dict[str, int] = {}
# Bound a follower's wait to the documented SSH-ready envelope (~3 minutes).
_PRELUDE_WAIT_SECONDS = 180.0


def _vm_key(vm_config: VmConfig) -> str:
    return vm_config.ec2_instance_id or vm_config.vm_name or ""


def clear_prelude_state(instance_id: str | None = None) -> None:
    """Drop in-flight and confirmed prelude state. Test / replay helper."""
    with _FLIGHTS_GUARD:
        if instance_id is None:
            _FLIGHTS.clear()
            _CONFIRMED_UP.clear()
            return
        _FLIGHTS.pop(instance_id, None)
        _CONFIRMED_UP.pop(instance_id, None)


def _run_prelude(vm_config: VmConfig, activity: bool) -> None:
    if ensure_vm_running(vm_config):
        touch_last_up(vm_config)
        if vm_config.last_up:
            with _FLIGHTS_GUARD:
                _CONFIRMED_UP[_vm_key(vm_config)] = vm_config.last_up


def prepare_runtime(vm_config, *, wait=True, activity=True):
    """Clear the way for a wake/command.

    `activity=False` (a scheduled routine, todo 4754) skips the
    `last_active_at` write: scheduling is not user activity and must not keep
    a node awake. Everything else (stop-lock wait, stop-requested staleness)
    is unchanged.
    """
    require_node_enabled(vm_config)
    if activity:
        vm_service.touch_activity(vm_config)
    if not vm_config.id or not vm_config.ec2_instance_id or not vm_config.ec2_region:
        return True
    action = vm_service.idle_stop_action(vm_config)
    deadline = time.monotonic() + STOP_LOCK_SECONDS
    while pipeline_lock.is_locked(action, STOP_LOCK_SECONDS):
        vm_config.last_up = None
        with _FLIGHTS_GUARD:
            _CONFIRMED_UP.pop(_vm_key(vm_config), None)
        if not wait:
            return False
        if time.monotonic() >= deadline:
            raise TimeoutError("idle-stop lock did not clear")
        time.sleep(1)
    stop = pipeline_lock.get_marker(action, "stop_requested")
    if stop:
        key = _vm_key(vm_config)
        cutoff = int(stop.timestamp())
        if vm_config.last_up and vm_config.last_up <= cutoff:
            vm_config.last_up = None
        with _FLIGHTS_GUARD:
            if _CONFIRMED_UP.get(key, 0) <= cutoff:
                _CONFIRMED_UP.pop(key, None)
    return True


def ensure_and_touch_vm(vm_config: VmConfig, activity: bool = True) -> None:
    """Ensure the EC2 VM is running and update last_up timestamp.

    Concurrent callers for the same VM join one in-flight prelude (describe,
    SSH readiness, last_up write). last_up is still written on the whole
    stale branch, as it was before this change.
    """
    prepare_runtime(vm_config, activity=activity)
    if not (vm_config.vm_name and vm_config.vm_name.startswith("ssh:")):
        return
    if not vm_config.ec2_instance_id or not vm_config.ec2_region:
        return
    if not _is_stale(vm_config.last_up):
        return

    key = _vm_key(vm_config)
    with _FLIGHTS_GUARD:
        confirmed = _CONFIRMED_UP.get(key)
        if confirmed and not _is_stale(confirmed):
            vm_config.last_up = confirmed
            return
        flight = _FLIGHTS.get(key)
        if flight is None:
            flight = {"event": threading.Event(), "error": None, "last_up": None}
            _FLIGHTS[key] = flight
            leader = True
        else:
            leader = False

    if not leader:
        done = flight["event"].wait(timeout=_PRELUDE_WAIT_SECONDS)
        if done and flight["error"] is None:
            if flight["last_up"]:
                vm_config.last_up = flight["last_up"]
            return
        # Leader still running, or it failed: do not re-raise its exception
        # on this thread. Take the prelude independently so a burst is not
        # all-or-nothing.
        with _FLIGHTS_GUARD:
            confirmed = _CONFIRMED_UP.get(key)
            if confirmed and not _is_stale(confirmed):
                vm_config.last_up = confirmed
                return
        _run_prelude(vm_config, activity)
        return

    try:
        _run_prelude(vm_config, activity)
        flight["last_up"] = vm_config.last_up
    except Exception as exc:
        flight["error"] = exc
        raise
    finally:
        flight["event"].set()
        with _FLIGHTS_GUARD:
            if _FLIGHTS.get(key) is flight:
                del _FLIGHTS[key]
