"""Read-only health checks for default execution nodes (todo 5124 S5).

The check reads EC2 state, SSH reachability, the file-service health endpoint,
the node ``REVISION`` and the last idle-stop decision. A node that is not
running is never dialled with SSH, so a hibernating node cannot be woken by a
health pass. Anomalies are alerted through the existing gateway once per
node/kind until the node recovers.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Optional

from loguru import logger

from agent.node_state import DatabaseMarkers
from agent.node_transport import NodeTransportError, SSHNodeTransport, parse_ssh_target
from agent.node_upgrade import get_target_revision, resolve_targets
from storage.service import gateway as gateway_service
from storage.service import user_preference as user_pref_service
from storage.service.user import get_module_maintainer_user_id

IDLE_STOP_ACTION = "idle_stop_nodes"
IDLE_STOP_DECISIONS_MARKER = "last_decisions"
IDLE_STOP_STALE_SECONDS = 15 * 60
HEALTH_ACTION = "node_health"
ALERT_STATE_MARKER = "node_alert_state"
MESSAGE_TYPE = "node_health"
DESCRIBE_TIMEOUT_SECONDS = 10


def _default_ec2_client(region: str):
    import boto3
    from botocore.config import Config as BotoConfig

    config = BotoConfig(
        connect_timeout=5,
        read_timeout=DESCRIBE_TIMEOUT_SECONDS,
        retries={"max_attempts": 2, "mode": "standard"},
    )
    return boto3.client("ec2", region_name=region, config=config)


def _describe_instance(ec2_client_factory, region: str, instance_id: str) -> dict:
    client = ec2_client_factory(region)
    response = client.describe_instances(InstanceIds=[instance_id])
    instances = [
        instance
        for reservation in response.get("Reservations", [])
        for instance in reservation.get("Instances", [])
    ]
    if not instances:
        raise RuntimeError("instance_not_found")
    instance = instances[0]
    return {
        "state": instance.get("State", {}).get("Name", "unknown"),
        "hibernation_configured": bool(
            instance.get("HibernationOptions", {}).get("Configured")
        ),
        "private_ip": instance.get("PrivateIpAddress"),
    }


def _endpoint(node) -> Optional[str]:
    try:
        _, host, port = parse_ssh_target(node.vm_name)
    except NodeTransportError:
        return None
    return f"{host.lower()}:{port}"


def _iso(value) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return str(value)


def _epoch(value) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.timestamp()
    if isinstance(value, (int, float)):
        return float(value)
    try:
        text = str(value)
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


def _idle_stop_state(markers, node, ec2_info) -> dict:
    last_success = markers.last_success(IDLE_STOP_ACTION)
    stop_action = f"node-idle-stop:{node.ec2_region}:{node.ec2_instance_id}"
    stop_requested = markers.get_timestamp(stop_action, "stop_requested")
    decision = None
    decisions_at = None
    raw = markers.get_text(IDLE_STOP_ACTION, IDLE_STOP_DECISIONS_MARKER)
    if raw:
        try:
            payload = json.loads(raw)
            if isinstance(payload, dict):
                decisions = payload.get("decisions") or {}
                decisions_at = payload.get("at")
                endpoint = _endpoint(node)
                if endpoint and isinstance(decisions, dict):
                    decision = decisions.get(endpoint)
        except (ValueError, TypeError):
            decision = None
    return {
        "last_success": _iso(last_success),
        "stop_requested": _iso(stop_requested),
        "last_decisions_at": decisions_at,
        "decision": decision,
        "last_active_at": node.last_active_at,
        "last_up": node.last_up,
        "hibernation_configured": ec2_info.get("hibernation_configured"),
        "_last_success_dt": last_success,
    }


def _anomaly(kind: str, detail: str = "") -> dict:
    return {"kind": kind, "detail": detail[:160]}


def _check_running_node(node, repo, expected, transport_factory):
    transport = None
    anomalies = []
    ssh_error = None
    service_status = None
    http_code = None
    revision = None
    previous = None
    try:
        transport = transport_factory(node)
        service_status = transport.service_status()
        http_code = transport.health_http_code()
        revision = (transport.read_file(f"{repo}/REVISION") or "").strip() or None
        previous = (transport.read_file(f"{repo}/REVISION_PREVIOUS") or "").strip() or None
    except Exception as exc:
        ssh_error = f"{type(exc).__name__}: {exc}"[:160]
        anomalies.append(_anomaly("ssh_unreachable", ssh_error))
    finally:
        close = getattr(transport, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass
    if ssh_error is None:
        if service_status != "active":
            anomalies.append(_anomaly("service_inactive", f"service={service_status}"))
        if http_code != "200":
            anomalies.append(_anomaly("health_failed", f"http={http_code}"))
        if expected and revision != expected:
            anomalies.append(
                _anomaly("revision_mismatch", f"revision={revision or 'missing'} expected={expected}")
            )
    return {
        "ssh": "ok" if ssh_error is None else "unreachable",
        "ssh_error": ssh_error,
        "service_status": service_status,
        "health_http": http_code,
        "revision": revision,
        "previous_revision": previous,
        "anomalies": anomalies,
    }


def _check_node(
    user_id,
    node,
    *,
    expected_revision,
    transport_factory,
    ec2_client_factory,
    markers,
    now,
):
    repo = None
    try:
        from agent.node_upgrade import node_repo_path

        repo = node_repo_path(node.work_dir)
    except Exception:
        repo = None
    expected = expected_revision or get_target_revision(user_id, node.name, markers)
    result = {
        "user_id": user_id,
        "name": node.name,
        "ec2_instance_id": node.ec2_instance_id,
        "ec2_region": node.ec2_region,
        "ec2_state": None,
        "skipped": False,
        "repo": repo,
        "expected_revision": expected,
        "ssh": None,
        "ssh_error": None,
        "service_status": None,
        "health_http": None,
        "revision": None,
        "previous_revision": None,
        "idle_stop": None,
        "anomalies": [],
    }
    try:
        ec2_info = _describe_instance(
            ec2_client_factory, node.ec2_region, node.ec2_instance_id
        )
    except Exception as exc:
        ec2_info = {"state": "unknown", "hibernation_configured": None}
        result["ec2_state"] = "unknown"
        result["anomalies"].append(
            _anomaly("ec2_error", f"{type(exc).__name__}: {exc}")
        )
    else:
        result["ec2_state"] = ec2_info["state"]

    idle_state = _idle_stop_state(markers, node, ec2_info)
    last_success_dt = idle_state.pop("_last_success_dt", None)
    result["idle_stop"] = idle_state
    decision = idle_state.get("decision")
    if decision and (decision == "unverified_endpoint" or decision.startswith("unknown")):
        result["anomalies"].append(_anomaly("idle_stop_unverified", f"decision={decision}"))
    last_success_epoch = _epoch(last_success_dt)
    if last_success_epoch is not None:
        age = now - last_success_epoch
        if age > IDLE_STOP_STALE_SECONDS:
            result["anomalies"].append(
                _anomaly("idle_stop_stale", f"age_seconds={int(age)}")
            )

    state = result["ec2_state"]
    if state == "running" and repo:
        runtime = _check_running_node(node, repo, expected, transport_factory)
        result.update(
            {
                "ssh": runtime["ssh"],
                "ssh_error": runtime["ssh_error"],
                "service_status": runtime["service_status"],
                "health_http": runtime["health_http"],
                "revision": runtime["revision"],
                "previous_revision": runtime["previous_revision"],
            }
        )
        result["anomalies"].extend(runtime["anomalies"])
    elif state == "running" and not repo:
        result["anomalies"].append(_anomaly("no_work_dir"))
    elif state in ("terminated", "shutting-down"):
        result["anomalies"].append(_anomaly("ec2_not_running", f"state={state}"))
    else:
        # stopped/stopping/pending: never dial SSH, never wake.
        result["skipped"] = True
    result["ok"] = not result["anomalies"]
    return result


def _load_alert_state(markers) -> dict:
    raw = markers.get_text(HEALTH_ACTION, ALERT_STATE_MARKER)
    if not raw:
        return {}
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _anomaly_key(entry) -> str:
    return f"{entry['user_id']}:{entry['node']}:{entry['kind']}"


def _alert_text(new_entries, language: str, checked_at: str) -> str:
    lines = []
    for entry in new_entries:
        detail = f" ({entry['detail']})" if entry.get("detail") else ""
        if language == "zhs":
            lines.append(f"- 用户 {entry['user_id']} 节点 {entry['node']}：{entry['kind']}{detail}")
        else:
            lines.append(f"- user {entry['user_id']} node {entry['node']}: {entry['kind']}{detail}")
    if language == "zhs":
        header = f"节点体检异常（{checked_at}）："
    else:
        header = f"Node health anomalies ({checked_at}):"
    return header + "\n" + "\n".join(lines)


def _language_for(user_id: Optional[int]) -> str:
    if user_id is None:
        return "en"
    try:
        return user_pref_service.get_language(user_id)
    except Exception:
        return "en"


def run_health_check(
    *,
    nodes=None,
    user_specs=(),
    all_default: bool = False,
    expected_revision: Optional[str] = None,
    notify: bool = False,
    dry_run: bool = False,
    transport_factory=SSHNodeTransport,
    ec2_client_factory=None,
    markers=None,
    notifier=None,
    maintainer_user_id=None,
    now: Optional[float] = None,
) -> dict:
    ec2_factory = ec2_client_factory or _default_ec2_client
    store = markers or DatabaseMarkers()
    now_ts = time.time() if now is None else float(now)
    if nodes is None:
        resolved, skipped = resolve_targets(
            user_specs, all_default=all_default, markers=store
        )
    else:
        resolved, skipped = list(nodes), []
    results = []
    for user_id, node in resolved:
        results.append(
            _check_node(
                user_id,
                node,
                expected_revision=expected_revision,
                transport_factory=transport_factory,
                ec2_client_factory=ec2_factory,
                markers=store,
                now=now_ts,
            )
        )
    anomalies = [
        {
            "user_id": result["user_id"],
            "node": result["name"],
            "kind": anomaly["kind"],
            "detail": anomaly.get("detail", ""),
        }
        for result in results
        for anomaly in result["anomalies"]
    ]
    checked_at = (
        datetime.fromtimestamp(now_ts, timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )
    new_anomalies = []
    alerted = False
    alert_error = None
    if notify:
        previous = _load_alert_state(store)
        current_keys = {_anomaly_key(entry): entry for entry in anomalies}
        new_anomalies = [
            entry for key, entry in current_keys.items() if key not in previous
        ]
        recovered = [key for key in previous if key not in current_keys]
        if dry_run:
            logger.info(
                "node-health dry_run new_anomalies={} recovered={}",
                len(new_anomalies),
                len(recovered),
            )
        else:
            send_fn = notifier or gateway_service.send
            recipient = (
                maintainer_user_id
                if maintainer_user_id is not None
                else get_module_maintainer_user_id()
            )
            state = {k: v for k, v in previous.items() if k in current_keys}
            if new_anomalies:
                if recipient is None:
                    alert_error = "maintainer_not_configured"
                else:
                    text = _alert_text(
                        new_anomalies, _language_for(recipient), checked_at
                    )
                    try:
                        outcome = send_fn(recipient, text, message_type=MESSAGE_TYPE)
                        success = bool(outcome)
                        if not success:
                            alert_error = "gateway_send_failed"
                    except Exception as exc:
                        success = False
                        alert_error = f"gateway_error:{type(exc).__name__}"
                    if success:
                        alerted = True
                        for entry in new_anomalies:
                            state[_anomaly_key(entry)] = checked_at
            if state:
                store.set_text(
                    HEALTH_ACTION,
                    ALERT_STATE_MARKER,
                    json.dumps(state, sort_keys=True),
                )
            else:
                store.delete(HEALTH_ACTION, ALERT_STATE_MARKER)
    summary = {
        "action": "node_health_check",
        "status": "ok",
        "checked_at": checked_at,
        "dry_run": dry_run,
        "notify": notify,
        "nodes": results,
        "anomalies": anomalies,
        "new_anomalies": new_anomalies,
        "alerted": alerted,
        "alert_error": alert_error,
        "skipped": skipped,
        "ok": not anomalies,
    }
    logger.info(
        "node-health nodes={} anomalies={} new={} alerted={} dry_run={}",
        len(results),
        len(anomalies),
        len(new_anomalies),
        alerted,
        dry_run,
    )
    return summary
