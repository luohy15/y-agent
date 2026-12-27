"""Read-only node quota and cost-tag reconciliation (todo 5124 S6).

Checks every registered EC2 node row against the v1 quota policy and reconciles
AWS instances that carry the managed-node tags. The check never writes AWS or
the database; callers surface violations through the CLI or an alert path.

Policy defaults (overridable for tests/alerts via ``rule`` or env):
- one EC2 instance per user (v1: one default node; extra EC2 needs approval)
- managed instances must carry ``y-agent:managed=true``, ``y-agent:user``,
  ``y-agent:node`` and ``y-agent:template-version`` tags
- registered instances are tagged for their owner/node and tracked by AWS
- default template instance type ``t3.small``; other types warn as exceptions
- estimated managed-node monthly cost (managed or registered instances only) stays under
  ``NODE_QUOTA_MONTHLY_COST_USD`` (default 200); the account-wide total is reported separately
"""

from __future__ import annotations

import os
import time
from typing import Callable, Dict, Iterable, List, Optional

DEFAULT_REGION = "us-east-1"
DEFAULT_MAX_EC2_PER_USER = 1
DEFAULT_MONTHLY_COST_THRESHOLD_USD = 200.0
DEFAULT_ALLOWED_INSTANCE_TYPES = ("t3.small",)
TAG_MANAGED = "y-agent:managed"
TAG_USER = "y-agent:user"
TAG_NODE = "y-agent:node"
TAG_TEMPLATE_VERSION = "y-agent:template-version"
MANAGED_TAG_VALUE = "true"

# Approximate us-east-1 on-demand Linux monthly cost (730 hours), USD.
MONTHLY_INSTANCE_COST_USD = {
    "t3.nano": 3.768,
    "t3.micro": 7.536,
    "t3.small": 15.072,
    "t3.medium": 30.144,
    "t3.large": 60.288,
    "t3.xlarge": 120.576,
    "t3.2xlarge": 241.152,
    "m5.large": 70.08,
    "m6i.large": 70.08,
    "m6a.large": 64.24,
}


def _load_rows() -> List[tuple]:
    from storage.repository import vm_config as vm_repo

    return vm_repo.list_ec2_configs()


def _public_user_id(user_id: int) -> Optional[str]:
    try:
        from storage.repository import user as user_repo

        row = user_repo.get_user_by_id(user_id)
    except Exception:
        return None
    return getattr(row, "user_id", None) if row else None


def _ec2_client(region: str):
    import boto3

    return boto3.client("ec2", region_name=region)


def _tags(resource: Dict) -> Dict[str, str]:
    return {
        str(tag.get("Key")): str(tag.get("Value"))
        for tag in (resource.get("Tags") or [])
        if tag.get("Key") is not None
    }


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


def _state(instance: Dict) -> str:
    return str(((instance.get("State") or {}).get("Name") or "")).strip()


def _env_float(name: str, default: float) -> float:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        return default


def _env_types(default: Iterable[str]) -> List[str]:
    raw = (os.environ.get("NODE_QUOTA_ALLOWED_INSTANCE_TYPES") or "").strip()
    if not raw:
        return list(default)
    return [part.strip() for part in raw.split(",") if part.strip()]


def _instance_cost(instance_type: str) -> Optional[float]:
    return MONTHLY_INSTANCE_COST_USD.get(instance_type)


def _violation(code: str, message: str, **extra) -> Dict:
    entry = {"code": code, "message": message}
    entry.update(extra)
    return entry


def check_quota(
    *,
    rows: Optional[List[tuple]] = None,
    ec2_factory: Optional[Callable[[str], object]] = None,
    public_user_id: Optional[Callable[[int], Optional[str]]] = None,
    max_ec2_per_user: Optional[int] = None,
    monthly_cost_threshold_usd: Optional[float] = None,
    allowed_instance_types: Optional[Iterable[str]] = None,
) -> Dict:
    """Read-only quota/tag/cost reconciliation report."""
    load_rows = rows if rows is not None else _load_rows()
    factory = ec2_factory or _ec2_client
    public_id_of = public_user_id or _public_user_id
    max_per_user = max_ec2_per_user if max_ec2_per_user is not None else _env_int(
        "NODE_QUOTA_MAX_EC2_PER_USER", DEFAULT_MAX_EC2_PER_USER
    )
    threshold = (
        monthly_cost_threshold_usd
        if monthly_cost_threshold_usd is not None
        else _env_float("NODE_QUOTA_MONTHLY_COST_USD", DEFAULT_MONTHLY_COST_THRESHOLD_USD)
    )
    allowed_types = list(
        allowed_instance_types if allowed_instance_types is not None
        else _env_types(DEFAULT_ALLOWED_INSTANCE_TYPES)
    )

    registered: List[Dict] = []
    by_instance_id: Dict[str, List[Dict]] = {}
    per_user_counts: Dict[int, int] = {}
    registered_counts: Dict[str, int] = {}
    regions = {DEFAULT_REGION}
    for user_id, config in load_rows:
        instance_id = (getattr(config, "ec2_instance_id", "") or "").strip()
        if not instance_id:
            continue
        region = (getattr(config, "ec2_region", "") or "").strip() or DEFAULT_REGION
        per_user_counts[user_id] = per_user_counts.get(user_id, 0) + 1
        registered_counts[instance_id] = registered_counts.get(instance_id, 0) + 1
        regions.add(region)
        entry = {
            "user_id": user_id,
            "public_user_id": public_id_of(user_id),
            "vm_config_id": getattr(config, "id", None),
            "node": getattr(config, "name", "default") or "default",
            "ec2_instance_id": instance_id,
            "ec2_region": region,
            "enabled": bool(getattr(config, "enabled", True)),
        }
        registered.append(entry)
        by_instance_id.setdefault(instance_id, []).append(entry)

    instances: List[Dict] = []
    for region in sorted(regions):
        try:
            found = _list_instances(factory(region))
        except Exception as exc:
            instances.append({
                "region": region,
                "instance_id": None,
                "state": "describe_failed",
                "instance_type": "",
                "tags": {},
                "error": type(exc).__name__,
            })
            continue
        for instance in found:
            if _state(instance) in ("terminated", "shutting-down"):
                continue
            instance_id = instance.get("InstanceId") or ""
            instances.append({
                "region": region,
                "instance_id": instance_id,
                "state": _state(instance),
                "instance_type": instance.get("InstanceType") or "",
                "tags": _tags(instance),
            })

    violations: List[Dict] = []
    warnings: List[Dict] = []

    for user_id, count in sorted(per_user_counts.items()):
        if count > max_per_user:
            violations.append(_violation(
                "ec2_count_exceeded",
                f"user {user_id} has {count} EC2 node row(s), limit {max_per_user}; extra EC2 requires approval",
                user_id=user_id,
                count=count,
                limit=max_per_user,
            ))
    for instance_id, count in sorted(registered_counts.items()):
        if count > 1:
            violations.append(_violation(
                "duplicate_instance_registration",
                f"instance {instance_id} is registered {count} times in vm_config",
                instance_id=instance_id,
                count=count,
            ))

    seen_ids = {item["instance_id"] for item in instances if item.get("instance_id")}
    managed_ids = set()
    managed_cost = 0.0
    managed_cost_known = True
    account_cost = 0.0
    account_cost_known = True
    for item in instances:
        if item.get("state") == "describe_failed":
            warnings.append(_violation(
                "region_describe_failed",
                f"could not describe instances in {item['region']}: {item.get('error')}",
                region=item["region"],
            ))
            continue
        instance_id = item.get("instance_id") or ""
        tags = item.get("tags") or {}
        managed = tags.get(TAG_MANAGED) == MANAGED_TAG_VALUE
        tracked_entries = by_instance_id.get(instance_id, [])
        in_scope = managed or bool(tracked_entries)
        cost = _instance_cost(item.get("instance_type") or "")
        if cost is None:
            account_cost_known = False
        else:
            account_cost += cost
        if in_scope:
            if cost is None:
                managed_cost_known = False
                warnings.append(_violation(
                    "instance_cost_unknown",
                    f"managed/registered instance {instance_id} type {item.get('instance_type')!r} has no cost estimate",
                    instance_id=instance_id,
                    instance_type=item.get("instance_type"),
                ))
            else:
                managed_cost += cost
        if managed:
            managed_ids.add(instance_id)
            missing = [
                tag for tag in (TAG_USER, TAG_NODE, TAG_TEMPLATE_VERSION)
                if not tags.get(tag)
            ]
            if missing:
                violations.append(_violation(
                    "managed_instance_missing_tags",
                    f"managed instance {instance_id} is missing tags: {', '.join(missing)}",
                    instance_id=instance_id,
                    missing_tags=missing,
                ))
            if not tracked_entries:
                violations.append(_violation(
                    "orphan_managed_instance",
                    f"managed instance {instance_id} is not registered in vm_config",
                    instance_id=instance_id,
                    region=item.get("region"),
                ))
        for tracked in tracked_entries:
            expected_users = {str(tracked["user_id"])}
            if tracked.get("public_user_id"):
                expected_users.add(str(tracked["public_user_id"]))
            if not managed:
                warnings.append(_violation(
                    "registered_instance_untagged",
                    f"registered instance {instance_id} lacks {TAG_MANAGED}=true",
                    instance_id=instance_id,
                    user_id=tracked["user_id"],
                ))
            owner_tag = tags.get(TAG_USER)
            if owner_tag and owner_tag not in expected_users:
                violations.append(_violation(
                    "tag_mismatch",
                    f"instance {instance_id} owner tag {owner_tag!r} does not match user {tracked['user_id']}",
                    instance_id=instance_id,
                    user_id=tracked["user_id"],
                ))
            node_tag = tags.get(TAG_NODE)
            if node_tag and node_tag != tracked["node"]:
                violations.append(_violation(
                    "tag_mismatch",
                    f"instance {instance_id} node tag {node_tag!r} does not match {tracked['node']!r}",
                    instance_id=instance_id,
                    user_id=tracked["user_id"],
                ))
            if item.get("instance_type") and item["instance_type"] not in allowed_types:
                warnings.append(_violation(
                    "instance_type_exception",
                    f"instance {instance_id} type {item['instance_type']} is outside the default template",
                    instance_id=instance_id,
                    user_id=tracked["user_id"],
                    allowed_types=allowed_types,
                ))
    for entry in registered:
        if entry["ec2_instance_id"] not in seen_ids:
            warnings.append(_violation(
                "registered_instance_not_found",
                f"registered instance {entry['ec2_instance_id']} for user {entry['user_id']} was not found",
                instance_id=entry["ec2_instance_id"],
                user_id=entry["user_id"],
                region=entry["ec2_region"],
            ))

    if managed_cost > threshold:
        violations.append(_violation(
            "cost_threshold_exceeded",
            f"estimated managed-node monthly cost ${managed_cost:.2f} exceeds ${threshold:.2f}",
            estimated_monthly_usd=round(managed_cost, 2),
            threshold_usd=threshold,
        ))

    return {
        "generated_at_unix": int(time.time()),
        "registered_nodes": registered,
        "managed_instances": sorted(managed_ids),
        "instances": instances,
        "violations": violations,
        "warnings": warnings,
        "totals": {
            "registered_ec2_nodes": len(registered),
            "managed_instances": len(managed_ids),
            "estimated_monthly_usd": round(managed_cost, 2),
            "monthly_cost_threshold_usd": threshold,
            "cost_estimate_complete": managed_cost_known,
            "account_total_monthly_usd": round(account_cost, 2),
            "account_cost_estimate_complete": account_cost_known,
            "allowed_instance_types": allowed_types,
            "max_ec2_per_user": max_per_user,
        },
        "ok": not violations,
    }
