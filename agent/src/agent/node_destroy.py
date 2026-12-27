"""Safe destroy flow for a user's default EC2 execution node (todo 5124 S6).

Maintainer-only and irreversible. The flow is idempotent and re-entrant:

1. Read the plaintext registry row and discover the node's AWS resources
   (instance, attached/dedicated security groups, key pair, RDS ingress rules).
2. Refuse while a chat or detached process is still running on the node.
3. Disable new entry on the node, re-check activity, then terminate the
   instance (never taking a snapshot unless explicitly requested).
4. Wait for termination, revoke RDS ingress rules referencing the node's
   dedicated security groups, delete the key pair and those security groups.
5. Delete the ``vm_config`` row and write append-only lifecycle audit events.

Every read-only plan item can be inspected with ``dry_run=True``: a dry run
performs no AWS mutation and no database write.
"""

from __future__ import annotations

import os
import time
from typing import Callable, Dict, Iterable, List, Optional

from botocore.exceptions import ClientError

DEFAULT_NODE = "default"
DEFAULT_REGION = "us-east-1"
TAG_MANAGED = "y-agent:managed"
TAG_USER = "y-agent:user"
TAG_NODE = "y-agent:node"
TAG_TEMPLATE_VERSION = "y-agent:template-version"
MANAGED_TAG_VALUE = "true"
TERMINATED_WAIT_SECONDS = 300
SG_DELETE_ATTEMPTS = 5
SG_DELETE_INTERVAL_SECONDS = 3


class DestroyRefused(RuntimeError):
    """A safety precondition refused the destroy before any AWS mutation."""


class DestroyFailed(RuntimeError):
    """The destroy began but did not finish; the audit row records the failure."""


def _error_code(exc: ClientError) -> str:
    return str((exc.response or {}).get("Error", {}).get("Code", ""))


def _tags(resource: Dict) -> Dict[str, str]:
    return {
        str(tag.get("Key")): str(tag.get("Value"))
        for tag in (resource.get("Tags") or [])
        if tag.get("Key") is not None
    }


def _state(instance: Dict) -> str:
    return str(((instance.get("State") or {}).get("Name") or "")).strip()


def _sg_ids(instance: Dict) -> set:
    return {
        sg["GroupId"]
        for sg in (instance.get("SecurityGroups") or [])
        if sg.get("GroupId")
    }


def _ec2_client(region: str):
    import boto3

    return boto3.client("ec2", region_name=region)


def _load_config(user_id: int):
    from storage.service import vm_config as vm_service

    return vm_service.get_plain_config(user_id, DEFAULT_NODE)


def running_chat_count(user_id: int, node: str) -> int:
    from storage.repository import chat as chat_repo

    return chat_repo.count_running_chats_for_node(user_id, node)


def _scan_running_processes() -> List[Dict]:
    """Read running detached process records (same shape idle-stop uses)."""
    import boto3

    table = os.environ.get("DYNAMODB_TABLE", "y-agent-jobs")
    region = os.environ.get("AWS_REGION", DEFAULT_REGION)
    client = boto3.client("dynamodb", region_name=region)
    kwargs = dict(
        TableName=table,
        FilterExpression="begins_with(id, :prefix) AND #s = :running",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={
            ":prefix": {"S": "proc-"},
            ":running": {"S": "running"},
        },
    )
    records: List[Dict] = []
    while True:
        response = client.scan(**kwargs)
        for item in response.get("Items", []):
            records.append({
                "chat_id": (item.get("chat_id") or {}).get("S", ""),
                "user_id": int((item.get("user_id") or {}).get("N", "0") or 0),
                "target_id": (item.get("target_id") or {}).get("S", ""),
            })
        if not response.get("LastEvaluatedKey"):
            return records
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


def running_processes(user_id: int, node: str) -> List[Dict]:
    records = _scan_running_processes()
    matched = []
    for record in records:
        if int(record.get("user_id") or 0) != user_id:
            continue
        target = record.get("target_id") or ""
        canonical = DEFAULT_NODE if target in ("", DEFAULT_NODE, "ec2") else target
        if canonical == node:
            matched.append(record)
    return matched


def check_blockers(user_id: int, node: str = DEFAULT_NODE) -> List[str]:
    blockers: List[str] = []
    chats = running_chat_count(user_id, node)
    if chats:
        blockers.append(f"{chats} running chat(s) still target {node}")
    processes = running_processes(user_id, node)
    if processes:
        blockers.append(f"{len(processes)} running process(es) still target {node}")
    return blockers


def set_node_enabled(user_id: int, enabled: bool) -> None:
    from storage.service import vm_config as vm_service

    vm_service.set_default_enabled_for_lifecycle(user_id, enabled)


def delete_node_row(user_id: int) -> bool:
    from storage.service import vm_config as vm_service

    return vm_service.delete_default_node_after_destroy(user_id)


def record_audit(**kwargs) -> None:
    from storage.service import node_lifecycle_audit as audit_service

    audit_service.record_event(**kwargs)


def latest_destroy_event(user_id: int) -> Optional[Dict]:
    from storage.service import node_lifecycle_audit as audit_service

    return audit_service.latest_event(user_id, DEFAULT_NODE, "destroy")


def resolve_actor(explicit: Optional[str] = None) -> str:
    if explicit:
        text = str(explicit).strip()
        if not text:
            raise DestroyRefused("actor must not be empty")
        return text
    maintainer = (os.getenv("Y_AGENT_MODULE_MAINTAINER_USER_ID") or "").strip()
    caller = (os.getenv("Y_USER_ID") or "").strip()
    if maintainer and caller and maintainer != caller:
        raise DestroyRefused("the configured caller is not the module maintainer")
    identity = maintainer or caller
    if not identity:
        raise DestroyRefused(
            "actor identity is not configured; set Y_AGENT_MODULE_MAINTAINER_USER_ID or pass --actor"
        )
    return f"user:{identity}"


def resolve_target_user(value) -> tuple:
    """Resolve an internal numeric id or public user_id to ``(internal, public)``."""
    from storage.repository import user as user_repo

    text = str(value).strip()
    if not text:
        raise DestroyRefused("target user is required")
    row = None
    if text.isdigit():
        row = user_repo.get_user_by_id(int(text))
    if row is None:
        row = user_repo.get_user_by_user_id(text)
    if row is None or getattr(row, "deleted", False):
        raise DestroyRefused(f"unknown user: {text}")
    return row.id, row.user_id


def _list_instances(ec2) -> List[Dict]:
    instances: List[Dict] = []
    token = None
    while True:
        kwargs = {"NextToken": token} if token else {}
        response = ec2.describe_instances(**kwargs)
        for reservation in response.get("Reservations", []):
            instances.extend(reservation.get("Instances", []))
        token = response.get("NextToken")
        if not token:
            return instances


def _describe_instance(ec2, instance_id: str) -> Optional[Dict]:
    try:
        response = ec2.describe_instances(InstanceIds=[instance_id])
    except ClientError as exc:
        if _error_code(exc) in ("InvalidInstanceID.NotFound", "InvalidInstanceID.Malformed"):
            return None
        raise
    for reservation in response.get("Reservations", []):
        for instance in reservation.get("Instances", []):
            if instance.get("InstanceId") == instance_id:
                return instance
    return None


def _list_security_groups(ec2) -> List[Dict]:
    groups: List[Dict] = []
    token = None
    while True:
        kwargs = {"NextToken": token} if token else {}
        response = ec2.describe_security_groups(**kwargs)
        groups.extend(response.get("SecurityGroups", []))
        token = response.get("NextToken")
        if not token:
            return groups


def _list_key_pairs(ec2) -> List[Dict]:
    key_pairs: List[Dict] = []
    token = None
    while True:
        kwargs = {"NextToken": token} if token else {}
        response = ec2.describe_key_pairs(**kwargs)
        key_pairs.extend(response.get("KeyPairs", []))
        token = response.get("NextToken")
        if not token:
            return key_pairs


def _format_rule(rule: Dict) -> str:
    ports = rule.get("ip_protocol") or ""
    if rule.get("from_port") is not None:
        ports = f"{ports}/{rule['from_port']}-{rule['to_port']}"
    return (
        f"rds-ingress:{rule['group_id']}:{ports}<-{rule['source_group_id']}"
    )


def _build_plan(
    *,
    user_id: int,
    config,
    instance: Optional[Dict],
    security_groups: List[Dict],
    key_pair: Optional[Dict],
    rds_rules: List[Dict],
    keep_snapshot: bool,
    previous_ids: Optional[Dict] = None,
) -> Dict:
    instance_id = getattr(config, "ec2_instance_id", "") or ""
    tags = _tags(instance) if instance else {}
    volumes: List[str] = []
    if instance:
        for mapping in instance.get("BlockDeviceMappings") or []:
            volume_id = (mapping.get("Ebs") or {}).get("VolumeId")
            if volume_id:
                volumes.append(volume_id)
    template_version = tags.get(TAG_TEMPLATE_VERSION) or (
        (previous_ids or {}).get("template_version") or None
    )
    plan = {
        "user_id": user_id,
        "node": DEFAULT_NODE,
        "vm_config": {
            "id": getattr(config, "id", None),
            "ec2_instance_id": instance_id,
            "ec2_region": getattr(config, "ec2_region", "") or "",
            "enabled": bool(getattr(config, "enabled", True)),
        },
        "instance": None,
        "security_groups": security_groups,
        "key_pair": key_pair,
        "rds_ingress_rules": rds_rules,
        "template_version": template_version,
        "would_delete": [],
        "would_snapshot": [],
        "retained": [],
    }
    if instance is not None:
        plan["instance"] = {
            "instance_id": instance.get("InstanceId") or instance_id,
            "state": _state(instance),
            "instance_type": instance.get("InstanceType") or "",
            "key_name": instance.get("KeyName") or (key_pair or {}).get("name") or "",
            "volume_ids": volumes,
            "template_version": template_version,
        }
    elif instance_id:
        plan["instance"] = {
            "instance_id": instance_id,
            "state": "missing",
            "instance_type": "",
            "key_name": (key_pair or {}).get("name") or "",
            "volume_ids": volumes,
            "template_version": template_version,
        }

    delete_items: List[str] = []
    retained: List[str] = []
    if plan["instance"] and instance_id:
        delete_items.append(f"ec2:{instance_id}")
        for volume_id in volumes:
            delete_items.append(f"ebs:{volume_id}")
            if keep_snapshot and plan["instance"]["state"] not in ("terminated", "shutting-down"):
                plan["would_snapshot"].append(f"ebs-snapshot:{volume_id}")
    for group in security_groups:
        if group.get("delete"):
            delete_items.append(f"security-group:{group['group_id']}")
        else:
            retained.append(f"security-group:{group['group_id']}")
    if key_pair:
        if key_pair.get("delete"):
            delete_items.append(f"key-pair:{key_pair['name']}")
        else:
            retained.append(f"key-pair:{key_pair['name']}")
    for rule in rds_rules:
        delete_items.append(_format_rule(rule))
    if getattr(config, "id", None) is not None:
        delete_items.append(f"vm_config:{config.id}")
    plan["would_delete"] = delete_items
    plan["retained"] = retained
    return plan


def discover_resources(
    ec2,
    *,
    user_id: int,
    config,
    user_identifiers: Iterable[str],
    keep_snapshot: bool = False,
    previous_ids: Optional[Dict] = None,
) -> Dict:
    identifiers = {str(value) for value in user_identifiers}
    instance_id = (getattr(config, "ec2_instance_id", "") or "").strip()
    previous_ids = previous_ids or {}
    instance = _describe_instance(ec2, instance_id) if instance_id else None
    if instance is not None:
        tags = _tags(instance)
        owner_tag = tags.get(TAG_USER)
        if owner_tag and owner_tag not in identifiers:
            raise DestroyFailed(
                f"instance {instance_id} is tagged for another user; refusing to destroy it"
            )
        node_tag = tags.get(TAG_NODE)
        if node_tag and node_tag != DEFAULT_NODE:
            raise DestroyFailed(
                f"instance {instance_id} is tagged for node {node_tag!r}, not {DEFAULT_NODE}"
            )

    all_instances = _list_instances(ec2)
    active_others = [
        item for item in all_instances
        if item.get("InstanceId") != instance_id
        and _state(item) not in ("terminated", "shutting-down")
    ]
    all_groups = _list_security_groups(ec2)
    group_map = {group["GroupId"]: group for group in all_groups if group.get("GroupId")}

    attached_ids = _sg_ids(instance) if instance else set()
    tagged_ids = set()
    for group in all_groups:
        tags = _tags(group)
        if (
            tags.get(TAG_MANAGED) == MANAGED_TAG_VALUE
            and tags.get(TAG_USER) in identifiers
            and tags.get(TAG_NODE) == DEFAULT_NODE
            and group.get("GroupId")
        ):
            tagged_ids.add(group["GroupId"])
    candidate_ids = set(attached_ids) | tagged_ids
    for group_id in previous_ids.get("security_group_ids") or []:
        if group_id in group_map:
            candidate_ids.add(group_id)

    control_sg = (os.getenv("CONTROL_PLANE_SECURITY_GROUP_ID") or "").strip()
    security_groups: List[Dict] = []
    node_sg_ids = set()
    for group_id in sorted(candidate_ids):
        group = group_map.get(group_id)
        if group is None:
            continue
        used_by_other = any(group_id in _sg_ids(other) for other in active_others)
        shared = group_id == control_sg or used_by_other
        if shared:
            security_groups.append({
                "group_id": group_id,
                "name": group.get("GroupName") or "",
                "delete": False,
                "shared": True,
            })
        else:
            security_groups.append({
                "group_id": group_id,
                "name": group.get("GroupName") or "",
                "delete": True,
                "shared": False,
            })
            node_sg_ids.add(group_id)

    rds_rules: List[Dict] = []
    if node_sg_ids:
        for group in all_groups:
            group_id = group.get("GroupId")
            if not group_id or group_id in node_sg_ids:
                continue
            for permission in group.get("IpPermissions") or []:
                protocol = permission.get("IpProtocol")
                from_port = permission.get("FromPort")
                to_port = permission.get("ToPort")
                for pair in permission.get("UserIdGroupPairs") or []:
                    source = pair.get("GroupId")
                    if source in node_sg_ids:
                        rds_rules.append({
                            "group_id": group_id,
                            "source_group_id": source,
                            "ip_protocol": protocol,
                            "from_port": from_port,
                            "to_port": to_port,
                        })

    key_pairs = _list_key_pairs(ec2)
    key_map = {pair["KeyName"]: pair for pair in key_pairs if pair.get("KeyName")}
    key_name = (instance or {}).get("KeyName") or previous_ids.get("key_name") or ""
    if not key_name:
        for pair in key_pairs:
            tags = _tags(pair)
            if (
                tags.get(TAG_MANAGED) == MANAGED_TAG_VALUE
                and tags.get(TAG_USER) in identifiers
                and tags.get(TAG_NODE) == DEFAULT_NODE
            ):
                key_name = pair.get("KeyName") or ""
                break
    key_pair = None
    if key_name:
        stored = key_map.get(key_name)
        tags = _tags(stored) if stored else {}
        owner_tag = tags.get(TAG_USER)
        shared = any(other.get("KeyName") == key_name for other in active_others)
        if owner_tag and owner_tag not in identifiers:
            shared = True
        key_pair = {
            "name": key_name,
            "key_pair_id": stored.get("KeyPairId") if stored else None,
            "exists": stored is not None,
            "shared": shared,
            "delete": not shared and bool(key_name) and (stored is not None or instance is not None),
        }

    return _build_plan(
        user_id=user_id,
        config=config,
        instance=instance,
        security_groups=security_groups,
        key_pair=key_pair,
        rds_rules=rds_rules,
        keep_snapshot=keep_snapshot,
        previous_ids=previous_ids,
    )


def _resource_ids(plan: Dict, snapshot_ids: Optional[List[str]] = None) -> Dict:
    ids: Dict = {}
    vm_row = plan.get("vm_config") or {}
    if vm_row.get("id") is not None:
        ids["vm_config_id"] = vm_row["id"]
    instance = plan.get("instance")
    if instance and instance.get("instance_id"):
        ids["ec2_instance_id"] = instance["instance_id"]
    if instance and instance.get("volume_ids"):
        ids["volume_ids"] = list(instance["volume_ids"])
    delete_sgs = [
        group["group_id"] for group in plan.get("security_groups", [])
        if group.get("delete")
    ]
    if delete_sgs:
        ids["security_group_ids"] = delete_sgs
    key_pair = plan.get("key_pair")
    if key_pair and key_pair.get("name"):
        ids["key_name"] = key_pair["name"]
    rules = plan.get("rds_ingress_rules") or []
    if rules:
        ids["rds_security_group_ids"] = sorted({rule["group_id"] for rule in rules})
        ids["rds_rules_revoked"] = [_format_rule(rule) for rule in rules]
    if snapshot_ids:
        ids["snapshot_ids"] = list(snapshot_ids)
    return ids


def _wait_terminated(ec2, instance_id: str, timeout: float = TERMINATED_WAIT_SECONDS) -> None:
    deadline = time.monotonic() + timeout
    while True:
        instance = _describe_instance(ec2, instance_id)
        if instance is None or _state(instance) == "terminated":
            return
        if time.monotonic() >= deadline:
            raise DestroyFailed(f"timed out waiting for {instance_id} to terminate")
        time.sleep(min(3.0, max(0.0, deadline - time.monotonic())))


def _take_snapshots(ec2, plan: Dict, user_id: int) -> List[str]:
    instance = plan.get("instance") or {}
    volumes = list(instance.get("volume_ids") or [])
    if not volumes:
        raise DestroyFailed("--keep-snapshot requested but the instance has no EBS volumes")
    snapshot_ids: List[str] = []
    for volume_id in volumes:
        response = ec2.create_snapshot(
            VolumeId=volume_id,
            Description=f"y-agent node destroy backup user={user_id} node={DEFAULT_NODE}",
            TagSpecifications=[{
                "ResourceType": "snapshot",
                "Tags": [
                    {"Key": TAG_MANAGED, "Value": MANAGED_TAG_VALUE},
                    {"Key": TAG_USER, "Value": str(user_id)},
                    {"Key": TAG_NODE, "Value": DEFAULT_NODE},
                ],
            }],
        )
        snapshot_id = response.get("SnapshotId")
        if not snapshot_id:
            raise DestroyFailed(f"snapshot of {volume_id} returned no snapshot id")
        snapshot_ids.append(snapshot_id)
    return snapshot_ids


def _cleanup_resources(ec2, plan: Dict) -> List[str]:
    errors: List[str] = []
    for rule in plan.get("rds_ingress_rules") or []:
        permission = {"IpProtocol": rule["ip_protocol"]}
        if rule.get("from_port") is not None:
            permission["FromPort"] = rule["from_port"]
            permission["ToPort"] = rule["to_port"]
        permission["UserIdGroupPairs"] = [{"GroupId": rule["source_group_id"]}]
        try:
            ec2.revoke_security_group_ingress(
                GroupId=rule["group_id"],
                IpPermissions=[permission],
            )
        except ClientError as exc:
            if _error_code(exc) == "InvalidPermission.NotFound":
                continue
            errors.append(
                f"rds-ingress {rule['group_id']} <- {rule['source_group_id']}: "
                f"{_error_code(exc) or type(exc).__name__}"
            )
        except Exception as exc:
            errors.append(
                f"rds-ingress {rule['group_id']} <- {rule['source_group_id']}: "
                f"{type(exc).__name__}"
            )
    key_pair = plan.get("key_pair")
    if key_pair and key_pair.get("delete"):
        try:
            ec2.delete_key_pair(KeyName=key_pair["name"])
        except ClientError as exc:
            if _error_code(exc) != "InvalidKeyPair.NotFound":
                errors.append(f"key-pair {key_pair['name']}: {_error_code(exc) or type(exc).__name__}")
        except Exception as exc:
            errors.append(f"key-pair {key_pair['name']}: {type(exc).__name__}")
    for group in plan.get("security_groups") or []:
        if not group.get("delete"):
            continue
        group_id = group["group_id"]
        removed = False
        last_code = ""
        for attempt in range(SG_DELETE_ATTEMPTS):
            try:
                ec2.delete_security_group(GroupId=group_id)
                removed = True
                break
            except ClientError as exc:
                last_code = _error_code(exc)
                if last_code == "InvalidGroup.NotFound":
                    removed = True
                    break
                if last_code == "DependencyViolation" and attempt + 1 < SG_DELETE_ATTEMPTS:
                    time.sleep(SG_DELETE_INTERVAL_SECONDS)
                    continue
                errors.append(f"security-group {group_id}: {last_code or type(exc).__name__}")
                removed = True
                break
            except Exception as exc:
                errors.append(f"security-group {group_id}: {type(exc).__name__}")
                removed = True
                break
        if not removed:
            errors.append(f"security-group {group_id}: {last_code or 'unremoved'}")
    return errors


def _latest_previous_ids(user_id: int) -> Dict:
    event = latest_destroy_event(user_id)
    if not event or event.get("result") != "failed":
        return {}
    return dict(event.get("resource_ids") or {})


def destroy_default_node(
    actor: str,
    user_id: int,
    *,
    user_public_id: Optional[str] = None,
    dry_run: bool = False,
    confirm: bool = False,
    keep_snapshot: bool = False,
    ec2_factory: Optional[Callable[[str], object]] = None,
) -> Dict:
    """Plan or apply destroy for one user's default node.

    ``dry_run=True`` is read-only for both AWS and the database. ``confirm=True``
    is required for an apply run; without it the call refuses before any write.
    """
    config = _load_config(user_id)
    if config is None:
        raise DestroyFailed(f"no default node row for user {user_id}")
    region = (getattr(config, "ec2_region", "") or "").strip() or os.environ.get(
        "AWS_REGION", DEFAULT_REGION
    )
    identifiers = {str(user_id)}
    if user_public_id is not None and str(user_public_id).strip():
        identifiers.add(str(user_public_id).strip())
    factory = ec2_factory or _ec2_client
    ec2 = factory(region)

    previous_ids = _latest_previous_ids(user_id)
    plan = discover_resources(
        ec2,
        user_id=user_id,
        config=config,
        user_identifiers=identifiers,
        keep_snapshot=keep_snapshot,
        previous_ids=previous_ids,
    )
    blockers = check_blockers(user_id, DEFAULT_NODE)
    base = {
        "dry_run": dry_run,
        "user_id": user_id,
        "node": DEFAULT_NODE,
        "region": region,
        "actor": actor,
        "blockers": blockers,
        "plan": plan,
    }
    if dry_run:
        base["allowed"] = not blockers
        return base
    if not confirm:
        raise DestroyRefused("destroy is irreversible; pass --confirm to apply (or --dry-run to inspect)")
    if blockers:
        record_audit(
            actor=actor,
            user_id=user_id,
            node=DEFAULT_NODE,
            action="destroy",
            result="refused",
            resource_ids=_resource_ids(plan),
            template_version=plan.get("template_version"),
            detail="; ".join(blockers),
        )
        raise DestroyRefused("; ".join(blockers))

    was_enabled = bool(getattr(config, "enabled", True))
    if was_enabled:
        set_node_enabled(user_id, False)
        record_audit(
            actor=actor,
            user_id=user_id,
            node=DEFAULT_NODE,
            action="disable",
            result="succeeded",
            resource_ids=_resource_ids(plan),
            template_version=plan.get("template_version"),
            detail="disabled before destroy",
        )
    recheck = check_blockers(user_id, DEFAULT_NODE)
    if recheck:
        if was_enabled:
            set_node_enabled(user_id, True)
        record_audit(
            actor=actor,
            user_id=user_id,
            node=DEFAULT_NODE,
            action="destroy",
            result="refused",
            resource_ids=_resource_ids(plan),
            template_version=plan.get("template_version"),
            detail="; ".join(recheck),
        )
        raise DestroyRefused("; ".join(recheck))

    termination_started = False
    failure_recorded = False
    snapshots: List[str] = []
    instance = plan.get("instance") or {}
    instance_id = instance.get("instance_id") or ""
    try:
        if keep_snapshot and instance_id and instance.get("state") not in ("terminated", "shutting-down"):
            snapshots = _take_snapshots(ec2, plan, user_id)
        if instance_id and instance.get("state") not in ("terminated", "shutting-down", "missing"):
            ec2.terminate_instances(InstanceIds=[instance_id])
            termination_started = True
            _wait_terminated(ec2, instance_id)
        elif instance_id and instance.get("state") == "shutting-down":
            termination_started = True
            _wait_terminated(ec2, instance_id)
        errors = _cleanup_resources(ec2, plan)
        if errors:
            record_audit(
                actor=actor,
                user_id=user_id,
                node=DEFAULT_NODE,
                action="destroy",
                result="failed",
                resource_ids=_resource_ids(plan, snapshots),
                template_version=plan.get("template_version"),
                detail="; ".join(errors),
            )
            failure_recorded = True
            raise DestroyFailed("; ".join(errors))
        delete_node_row(user_id)
        audit_snapshots = list(dict.fromkeys(
            list(previous_ids.get("snapshot_ids") or []) + snapshots
        ))
        record_audit(
            actor=actor,
            user_id=user_id,
            node=DEFAULT_NODE,
            action="destroy",
            result="succeeded",
            resource_ids=_resource_ids(plan, audit_snapshots),
            template_version=plan.get("template_version"),
            detail="instance, security groups, key pair, RDS rules and vm_config row removed",
        )
        base.update({
            "dry_run": False,
            "terminated": bool(instance_id and instance.get("state") != "missing"),
            "snapshots": snapshots,
            "deleted": _resource_ids(plan, snapshots),
        })
        return base
    except DestroyRefused:
        raise
    except DestroyFailed as exc:
        if not termination_started and was_enabled:
            set_node_enabled(user_id, True)
        if not failure_recorded:
            record_audit(
                actor=actor,
                user_id=user_id,
                node=DEFAULT_NODE,
                action="destroy",
                result="failed",
                resource_ids=_resource_ids(plan, snapshots),
                template_version=plan.get("template_version"),
                detail=str(exc),
            )
        raise
    except Exception as exc:
        if not termination_started and was_enabled:
            set_node_enabled(user_id, True)
        record_audit(
            actor=actor,
            user_id=user_id,
            node=DEFAULT_NODE,
            action="destroy",
            result="failed",
            resource_ids=_resource_ids(plan, snapshots),
            template_version=plan.get("template_version"),
            detail=f"{type(exc).__name__}: {exc}",
        )
        raise DestroyFailed(f"{type(exc).__name__}: {exc}") from exc
