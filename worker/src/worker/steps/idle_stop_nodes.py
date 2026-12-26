"""Hibernate idle Linux nodes. An incomplete view of activity never permits a stop."""

from contextlib import contextmanager
import os
import time
from collections import defaultdict
from datetime import datetime, timezone

from loguru import logger

from agent import file_mirror
from agent.chat_target import _parse_address, _connect
from agent.ec2_wake import (
    ROUTINE_LOCK_TTL_SECONDS,
    STOP_LOCK_SECONDS,
    _ec2_client,
    routine_lock_prefix,
)
from agent.tools.ssh_exec import _shell_quote
from storage.repository import pipeline_lock, vm_config
from storage.service.vm_config import idle_stop_action, normalize_node_name
from worker.process_manager import get_running_processes

# A node-local guard (vm_config.idle_guard) answers "does this host still have
# its own work?" with its exit status. Any other outcome is unknown.
GUARD_TIMEOUT_SECONDS = 5


def _endpoint(node):
    addr = _parse_address(node.vm_name)
    return f"{addr[1].lower()}:{addr[2]}" if addr else None


def plan_stops(rows, work, now):
    groups = defaultdict(list)
    locations = defaultdict(set)
    names = {(owner, node.name) for owner, node in rows}
    work = {(owner, normalize_node_name(target)) for owner, target in work}
    unknown = {owner for owner, target in work if (owner, target) not in names}
    active_owners = {owner for owner, _ in work}
    anchors = {owner: _endpoint(node) for owner, node in rows if node.name == "default" and node.ec2_instance_id}
    for owner, node in rows:
        endpoint = _endpoint(node)
        locations[node.ec2_region, node.ec2_instance_id].add(endpoint)
        if endpoint:
            groups[endpoint].append((owner, node))
    result = {}
    for endpoint, members in groups.items():
        identities = {(node.ec2_region, node.ec2_instance_id) for _, node in members
                      if node.ec2_instance_id or node.ec2_region}
        cannot_wake = any(not node.ec2_instance_id and anchors.get(owner) != endpoint for owner, node in members)
        if cannot_wake or len(identities) != 1 or any(not region or not instance for region, instance in identities):
            reason = "missing_or_conflicting_ec2"
        elif len(locations[next(iter(identities))]) != 1:
            reason = "ambiguous_endpoint"
        elif any(node.platform not in (None, "linux") for _, node in members):
            reason = "unsupported_platform"
        elif any(owner in unknown or (owner, node.name) in work or
                 (node.name == "default" and owner in active_owners) for owner, node in members):
            reason = "running_work"
        elif any(node.last_active_at is not None and now - node.last_active_at < 900 for _, node in members):
            reason = "recent_activity"
        else:
            reason = "idle"
        result[endpoint] = reason
    return result


def _snapshot():
    rows, chats = vm_config.idle_snapshot()
    work = list(chats) + [(int(proc["user_id"]), proc.get("target_id")) for proc in get_running_processes()]
    return rows, plan_stops(rows, work, int(time.time()))


def _probe(rows, owner, node):
    """Decide whether the node is quiet enough to hibernate.

    One SSH session answers both questions: exactly one established sshd
    connection exists (our own probe), and the node-local `idle_guard` argv,
    when configured, exits 0. Returns "free" only when both hold; a busy or
    unknown answer never authorizes a stop.
    """
    anchor = next(config for uid, config in rows if uid == owner and config.name == "default")
    user, host, port = _parse_address(node.vm_name)
    outer = client = None
    try:
        channel = None
        if node.name != "default":
            anchor_user, anchor_host, anchor_port = _parse_address(anchor.vm_name)
            outer = _connect(anchor_host, anchor_port, anchor_user, anchor.api_token)
            channel = outer.get_transport().open_channel("direct-tcpip", (host, port), ("127.0.0.1", 0), timeout=5)
        client = _connect(host, port, user, node.api_token or anchor.api_token, sock=channel)
        _, stdout, _ = client.exec_command(f"ss -Htn state established '( sport = :{port} )'", timeout=5)
        lines = stdout.readlines()
        if stdout.channel.recv_exit_status() != 0 or len(lines) != 1:
            return "ssh_busy_or_unknown"
        if node.idle_guard and not _run_guard(client, node.idle_guard):
            return "guard_busy"
        return "free"
    finally:
        if client:
            client.close()
        if outer:
            outer.close()


def _run_guard(client, argv):
    """Run the guard argv on the same connection, bounded by GUARD_TIMEOUT_SECONDS.

    A channel timeout alone does not bound `recv_exit_status()`: paramiko waits
    on an exit-status event that carries no timeout, and a guard whose output
    fills the channel window stalls forever unless stdout is read. So this
    opens one session, drains stdout as it arrives, and gives up at the
    deadline by closing the channel. True only on a clean exit 0; a timeout
    reads as guard_busy and never blocks the sweep.
    """
    channel = None
    try:
        deadline = time.monotonic() + GUARD_TIMEOUT_SECONDS
        channel = client.get_transport().open_session()
        channel.settimeout(GUARD_TIMEOUT_SECONDS)
        channel.exec_command(" ".join(_shell_quote(part) for part in argv))
        while time.monotonic() < deadline:
            if channel.recv_ready():
                channel.recv(65536)  # drain; the guard's output is not used
            elif channel.exit_status_ready():
                while channel.recv_ready():
                    channel.recv(65536)
                return channel.recv_exit_status() == 0
            else:
                time.sleep(0.05)
        logger.info("idle-stop guard timed out after {}s", GUARD_TIMEOUT_SECONDS)
        return False
    except Exception as exc:
        logger.info("idle-stop guard failed: {}", exc)
        return False
    finally:
        if channel is not None:
            channel.close()


@contextmanager
def _file_mirror_transport(node):
    user, host, port = _parse_address(node.vm_name)
    client = _connect(host, port, user, node.api_token)
    try:
        deadline = time.monotonic() + file_mirror.PRE_STOP_TIMEOUT_SECONDS
        yield file_mirror.ParamikoRunner(client, deadline)
    finally:
        client.close()


def _file_mirror_catch_up(owner, node):
    """Bounded pre-stop mirror catch-up for the default node (todo 5069).

    Returns (allowed, mirrored). Failure or timeout returns (False, False) so
    the sweep refuses hibernation with guard_busy instead of stopping with
    stale S3 pointers. Non-default nodes and a missing S3 bucket skip catch-up
    and are not allowed to write a file-delivery stop marker.
    """
    if node.name != "default":
        return True, False
    bucket = os.environ.get("Y_AGENT_S3_BUCKET", "").strip()
    if not bucket:
        return True, False
    workspace_home = file_mirror.default_workspace_home()
    state_dir = file_mirror.default_state_dir()
    started = time.monotonic()
    try:
        with _file_mirror_transport(node) as runner:
            result = file_mirror.catch_up_mirror(
                runner,
                file_mirror.s3_client(),
                bucket,
                owner_id=owner,
                vm_name="default",
                workspace_home=workspace_home,
                state_dir=state_dir,
            )
    except Exception as exc:
        logger.warning(
            "idle-stop file mirror catch-up failed owner={} instance={}: {}",
            owner,
            node.ec2_instance_id,
            exc,
        )
        return False, False
    logger.info(
        "idle-stop file mirror catch-up owner={} elapsed_ms={} result={}",
        owner,
        round((time.monotonic() - started) * 1000.0, 1),
        result,
    )
    return bool(result.get("ok")), True


def _record_file_stop_transition(node, ec2):
    try:
        response = ec2.describe_instances(InstanceIds=[node.ec2_instance_id])
        reservations = response.get("Reservations") or []
        instances = reservations[0].get("Instances") if reservations else []
        instance = instances[0] if instances else {}
        transition = file_mirror.parse_state_transition_time(instance.get("StateTransitionReason"))
        if transition is None:
            logger.warning(
                "idle-stop could not parse stop transition; clearing file stop marker instance={}",
                node.ec2_instance_id,
            )
            file_mirror.clear_file_stop_marker(node.ec2_region, node.ec2_instance_id)
            return
        file_mirror.record_file_stop_stopped(node.ec2_region, node.ec2_instance_id, transition)
    except Exception as exc:
        logger.warning(
            "idle-stop record file stop transition failed instance={}: {}",
            node.ec2_instance_id,
            exc,
        )
        try:
            file_mirror.clear_file_stop_marker(node.ec2_region, node.ec2_instance_id)
        except Exception:
            pass


def _consider(rows, owner, node, endpoint, dry_run):
    action = idle_stop_action(node)
    if not pipeline_lock.try_acquire_exclusive_lock(action, STOP_LOCK_SECONDS):
        return "locked"
    try:
        if pipeline_lock.any_locked(routine_lock_prefix(node), ROUTINE_LOCK_TTL_SECONDS):
            return "routine_running"
        ec2 = _ec2_client(node.ec2_region)
        ids = [node.ec2_instance_id]
        instance = ec2.describe_instances(InstanceIds=ids)["Reservations"][0]["Instances"][0]
        if not _bound_endpoint(instance, endpoint):
            return "unverified_endpoint"
        if instance["State"]["Name"] == "stopped":
            return "already_stopped"
        if instance["State"]["Name"] != "running" or not instance["HibernationOptions"]["Configured"]:
            return "not_running_or_not_configured"
        probe = _probe(rows, owner, node)
        if probe != "free":
            return probe
        current, decisions = _snapshot()
        members = {(uid, config.id, config.name, config.ec2_region, config.ec2_instance_id, config.vm_name)
                   for uid, config in rows if _endpoint(config) == endpoint}
        current_members = {(uid, config.id, config.name, config.ec2_region, config.ec2_instance_id, config.vm_name)
                           for uid, config in current if _endpoint(config) == endpoint}
        if decisions.get(endpoint) != "idle" or current_members != members:
            return "changed"
        if dry_run:
            return "would_hibernate"
        allowed, mirrored = _file_mirror_catch_up(owner, node)
        if not allowed:
            return "guard_busy"
        marker_written = False
        try:
            if mirrored:
                file_mirror.write_file_stop_marker(node.ec2_region, node.ec2_instance_id)
                marker_written = True
            pipeline_lock.set_marker(action, "stop_requested", datetime.now(timezone.utc))
            ec2.stop_instances(InstanceIds=ids, Hibernate=True)
            ec2.get_waiter("instance_stopped").wait(InstanceIds=ids, WaiterConfig={"Delay": 3, "MaxAttempts": 100})
        except Exception:
            if marker_written:
                try:
                    file_mirror.clear_file_stop_marker(node.ec2_region, node.ec2_instance_id)
                except Exception as exc:
                    logger.warning("idle-stop clear file stop marker failed: {}", exc)
            raise
        if marker_written:
            _record_file_stop_transition(node, ec2)
        return "hibernated"
    finally:
        pipeline_lock.release_lock(action)


def _bound_endpoint(instance, endpoint):
    """Tenant-editable config alone is not authority to stop an EC2 instance."""
    host, _, port = endpoint.rpartition(":")
    if port == "22" and host in {instance.get(field, "").lower() for field in
                                 ("PrivateIpAddress", "PrivateDnsName", "PublicIpAddress", "PublicDnsName")}:
        return True
    return any(tag["Key"] == "y-agent:ssh-endpoint" and tag["Value"].lower() == endpoint
               for tag in instance.get("Tags", ()))


def handle_idle_stop_nodes(*, dry_run=False):
    rows, decisions = _snapshot()
    anchors = {owner: _endpoint(node) for owner, node in rows if node.name == "default"}
    children = defaultdict(set)
    pending = {}
    for owner, node in sorted(rows, key=lambda row: row[1].name != "default"):
        endpoint = _endpoint(node)
        if not endpoint or not node.ec2_instance_id or node.platform not in ("linux", None):
            continue
        if anchors.get(owner) != endpoint:
            children[anchors.get(owner)].add(endpoint)
        if decisions.get(endpoint) == "idle":
            pending.setdefault(endpoint, (owner, node))
    cleared = {"already_stopped", "hibernated"} | ({"would_hibernate"} if dry_run else set())
    while pending:
        ready = [endpoint for endpoint in pending
                 if all(decisions.get(child) in cleared for child in children[endpoint])]
        if not ready:
            decisions.update(dict.fromkeys(pending, "dependent_not_stopped"))
            break
        for endpoint in ready:
            owner, node = pending.pop(endpoint)
            try:
                decisions[endpoint] = _consider(rows, owner, node, endpoint, dry_run)
            except Exception as exc:
                decisions[endpoint] = f"unknown:{type(exc).__name__}"
    logger.info("idle-stop dry_run={} decisions={}", dry_run, decisions)
    return {"dry_run": dry_run, "decisions": decisions}
