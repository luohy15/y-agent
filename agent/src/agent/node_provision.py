"""Idempotent provisioning for a user's default EC2 execution node (todo 5124).

The maintainer runs this from the default node checkout (AWS profile plus the
tenant master key). ``dry_run=True`` performs read-only discovery and prints the
plan without AWS/DB writes or SSH session changes. Apply reuses existing
resources by tag/name, keeps every step re-entrant, and registers the default
``vm_config`` row through the storage service layer (tenant encryption stays in
the ORM). Node SSH goes through the control plane because the node security
group allows port 22 only from the control-plane security group.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import boto3
import paramiko
from botocore.exceptions import ClientError

TEMPLATE_VERSION = "v1"
DEFAULT_NODE = "default"
NODE_USER = "ec2-user"
NODE_HOME = f"/home/{NODE_USER}"
NODE_REPO_DIR = f"{NODE_HOME}/code/y-agent"
WORKSPACE_LINK = "/Users/roy/luohy15"
WORKSPACE_PARENT = "/Users/roy"
KERNEL_DIR = f"{WORKSPACE_LINK}/.agents"
SERVICE_NAME = "y-agent-file-service"
SLEEP_HOOK_PATH = f"/usr/lib/systemd/system-sleep/{SERVICE_NAME}"
SUDOERS_PATH = f"/etc/sudoers.d/99-{NODE_USER}-nopasswd"
VPC_CIDR_DEFAULT = "10.2.0.0/16"
DEFAULT_SUBNET_ID = "subnet-0b8b2aa11d32c00cf"
SSM_AMI_PARAMETER = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
REVISION_RE = re.compile(r"^[0-9a-f]{40}$")
FORBIDDEN_TENANT_ENV_KEYS = (
    "DATABASE_URL",
    "DATABASE_URL_DEV",
    "JWT_SECRET_KEY",
    "Y_AGENT_TENANT_MASTER_KEY",
    "Y_AGENT_TENANT_MASTER_KEY_ID",
    "Y_AGENT_TENANT_MASTER_KEYS",
    "Y_AGENT_TENANT_MASTER_KEY_PARAMETER",
)
DEVELOPER_ENV_KEYS = (
    "DATABASE_URL",
    "JWT_SECRET_KEY",
    "Y_AGENT_MODULE_MAINTAINER_USER_ID",
    "Y_AGENT_PHOTO_SIGNING_SECRET",
)


class ProvisionError(RuntimeError):
    """A provisioning precondition or step failed. No secrets in messages."""


@dataclass
class ProvisionConfig:
    user_id: int
    user_label: str
    mode: str
    region: str
    vpc_id: str
    subnet_id: str
    cp_sg_id: str
    rds_sg_id: str
    instance_type: str
    volume_size: int
    revision: str
    dry_run: bool
    node_name: str = DEFAULT_NODE
    template_version: str = TEMPLATE_VERSION

    @property
    def resource_name(self) -> str:
        return f"y-agent-user-{self.user_id}-{self.node_name}"

    @property
    def key_name(self) -> str:
        return self.resource_name

    @property
    def key_path(self) -> Path:
        workspace = os.environ.get("Y_AGENT_WORKSPACE") or "/Users/roy/luohy15"
        return Path(workspace) / ".ssh" / f"{self.key_name}-ed25519"

    @property
    def endpoint_tag(self) -> str:
        return "y-agent:ssh-endpoint"


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _prepare_environment() -> None:
    """Load the repo .env when the caller did not export it already."""
    from dotenv import load_dotenv

    if os.environ.get("DATABASE_URL") and os.environ.get("CONTROL_PLANE_HOST"):
        return
    candidates = [Path.cwd() / ".env"]
    workspace = os.environ.get("Y_AGENT_WORKSPACE") or "/Users/roy/luohy15"
    candidates.append(Path(workspace) / "code" / "y-agent" / ".env")
    for candidate in candidates:
        if candidate.is_file():
            load_dotenv(candidate, override=False)
            return


def _ensure_database() -> None:
    from storage.database.base import init_db
    from storage.global_config import load_global_config

    load_global_config()
    url = os.environ.get("DATABASE_URL_DEV") or os.environ.get("DATABASE_URL")
    if not url:
        raise ProvisionError("DATABASE_URL is not configured")
    init_db(url)


def resolve_target_user(spec: str) -> tuple[int, str]:
    from sqlalchemy import func

    from storage.database.base import get_db
    from storage.entity.user import UserEntity

    raw = (spec or "").strip()
    if not raw:
        raise ProvisionError("user id, public user id, or email is required")
    with get_db() as session:
        user = None
        if raw.isdigit():
            user = session.query(UserEntity).filter_by(id=int(raw), deleted=False).first()
        if user is None:
            user = (
                session.query(UserEntity)
                .filter(UserEntity.deleted.is_(False))
                .filter(func.lower(UserEntity.email) == raw.lower())
                .order_by(UserEntity.id.asc())
                .first()
            )
        if user is None:
            user = session.query(UserEntity).filter_by(user_id=raw, deleted=False).first()
        if user is None:
            raise ProvisionError(f"unknown user: {raw}")
        label = user.email or user.user_id or str(user.id)
        return int(user.id), label


def read_existing_config(user_id: int) -> Optional[dict]:
    """Read the default row through the repository (decrypts classified columns)."""
    from storage.repository import vm_config as repo

    try:
        config = repo.get_config(user_id, DEFAULT_NODE)
    except Exception as exc:
        raise ProvisionError(f"cannot read existing vm_config default row: {type(exc).__name__}") from exc
    if config is None:
        return None
    return {
        "id": config.id,
        "vm_name": config.vm_name or "",
        "work_dir": config.work_dir or "",
        "ec2_instance_id": config.ec2_instance_id or "",
        "ec2_region": config.ec2_region or "",
        "platform": config.platform,
        "namespace": config.namespace,
        "enabled": True if config.enabled is None else bool(config.enabled),
        "auth_mode": config.auth_mode,
        "idle_guard": config.idle_guard,
        "last_up": config.last_up,
        "last_active_at": config.last_active_at,
    }

def _control_plane_settings() -> dict:
    host = _env("CONTROL_PLANE_HOST") or _env("CONTROL_PLANE_ORIGIN_DOMAIN")
    if not host:
        raise ProvisionError("CONTROL_PLANE_HOST/CONTROL_PLANE_ORIGIN_DOMAIN is required for the SSH jump")
    return {
        "host": host,
        "user": _env("CONTROL_PLANE_USER", "roy"),
        "port": int(_env("CONTROL_PLANE_PORT", "22") or "22"),
        "key_path": Path(_env("CONTROL_PLANE_SSH_KEY", "/Users/roy/luohy15/.ssh/control-plane_roy")),
    }


def _open_control_plane(settings: Optional[dict] = None) -> paramiko.SSHClient:
    settings = settings or _control_plane_settings()
    key_path = settings["key_path"]
    if not key_path.is_file():
        raise ProvisionError(f"control-plane SSH key is missing: {key_path}")
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.connect(
            settings["host"],
            port=settings["port"],
            username=settings["user"],
            key_filename=str(key_path),
            timeout=10,
            banner_timeout=10,
            auth_timeout=10,
            look_for_keys=False,
            allow_agent=False,
        )
    except Exception as exc:
        client.close()
        raise ProvisionError(f"cannot connect to the control plane SSH jump: {type(exc).__name__}") from exc
    return client


def _exec(client: paramiko.SSHClient, command: str, *, timeout: float = 60,
          input_bytes: Optional[bytes] = None) -> tuple[int, str, str]:
    stdin, stdout, stderr = client.exec_command(command, timeout=timeout, get_pty=False)
    if input_bytes is not None:
        stdin.write(input_bytes)
        stdin.flush()
    stdin.channel.shutdown_write()
    out = stdout.read().decode("utf-8", "replace")
    err = stderr.read().decode("utf-8", "replace")
    status = stdout.channel.recv_exit_status()
    return status, out, err


def _read_control_plane_revision(cp: paramiko.SSHClient) -> str:
    status, out, _ = _exec(cp, "cat /opt/y-agent/REVISION", timeout=10)
    revision = out.strip()
    if status != 0 or not REVISION_RE.fullmatch(revision):
        raise ProvisionError("control-plane /opt/y-agent/REVISION is unavailable; pass --revision")
    return revision


def _resolve_revision(revision: Optional[str], cp: Optional[paramiko.SSHClient]) -> str:
    if revision:
        value = revision.strip()
        if not REVISION_RE.fullmatch(value):
            raise ProvisionError("--revision must be a full 40-hex lowercase SHA")
        return value
    return _read_control_plane_revision(cp)


def _open_node_client(cp: paramiko.SSHClient, host: str, key_path: Path,
                      *, deadline_seconds: float = 300.0) -> paramiko.SSHClient:
    pkey = _load_node_key(key_path)
    deadline = time.monotonic() + deadline_seconds
    last_error = "not attempted"
    while time.monotonic() < deadline:
        channel = None
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            channel = cp.get_transport().open_channel(
                "direct-tcpip", (host, 22), ("127.0.0.1", 0), timeout=10,
            )
            client.connect(
                host,
                port=22,
                username=NODE_USER,
                pkey=pkey,
                sock=channel,
                timeout=10,
                banner_timeout=10,
                auth_timeout=10,
                look_for_keys=False,
                allow_agent=False,
            )
            return client
        except Exception as exc:
            last_error = type(exc).__name__
            client.close()
            if channel is not None:
                channel.close()
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(3.0, remaining))
    raise ProvisionError(f"node SSH did not become ready through the control plane ({last_error})")


def _load_node_key(path: Path) -> paramiko.Ed25519Key:
    if not path.is_file():
        raise ProvisionError(f"node SSH private key is missing: {path}")
    text = path.read_text(encoding="utf-8")
    if not text.strip() or not text.lstrip().startswith("-----BEGIN OPENSSH PRIVATE KEY-----"):
        raise ProvisionError("node SSH key must be a non-empty OPENSSH ed25519 private key")
    try:
        return paramiko.Ed25519Key.from_private_key_file(str(path))
    except Exception as exc:
        raise ProvisionError("node SSH private key is not a parseable Ed25519 key") from exc


def _tags(cfg: ProvisionConfig, name: str) -> list[dict]:
    return [
        {"Key": "Name", "Value": name},
        {"Key": "y-agent:managed", "Value": "true"},
        {"Key": "y-agent:user", "Value": str(cfg.user_id)},
        {"Key": "y-agent:node", "Value": cfg.node_name},
        {"Key": "y-agent:template-version", "Value": cfg.template_version},
    ]


def _tag_map(tags: list[dict]) -> dict:
    return {item["Key"]: item["Value"] for item in tags or []}


def _required_tag_map(cfg: ProvisionConfig, name: str) -> dict:
    return _tag_map(_tags(cfg, name))


class AwsInventory:
    """Read-only AWS discovery plus the narrow writes apply needs."""

    def __init__(self, cfg: ProvisionConfig):
        self.cfg = cfg
        self.ec2 = boto3.client("ec2", region_name=cfg.region)
        self.ssm = boto3.client("ssm", region_name=cfg.region)

    def find_key_pair(self) -> Optional[dict]:
        try:
            response = self.ec2.describe_key_pairs(KeyNames=[self.cfg.key_name])
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "InvalidKeyPair.NotFound":
                return None
            raise
        items = response.get("KeyPairs", [])
        return items[0] if items else None

    def find_security_group(self) -> Optional[dict]:
        response = self.ec2.describe_security_groups(
            Filters=[
                {"Name": "group-name", "Values": [self.cfg.resource_name]},
                {"Name": "vpc-id", "Values": [self.cfg.vpc_id]},
            ]
        )
        groups = response.get("SecurityGroups", [])
        if len(groups) > 1:
            raise ProvisionError(f"multiple security groups named {self.cfg.resource_name}")
        return groups[0] if groups else None

    def describe_security_group(self, group_id: str) -> Optional[dict]:
        try:
            response = self.ec2.describe_security_groups(GroupIds=[group_id])
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("InvalidGroup.NotFound", "InvalidGroupId.NotFound"):
                return None
            raise
        groups = response.get("SecurityGroups", [])
        return groups[0] if groups else None

    def find_managed_instance(self) -> Optional[dict]:
        response = self.ec2.describe_instances(
            Filters=[
                {"Name": "tag:y-agent:managed", "Values": ["true"]},
                {"Name": "tag:y-agent:user", "Values": [str(self.cfg.user_id)]},
                {"Name": "tag:y-agent:node", "Values": [self.cfg.node_name]},
                {"Name": "instance-state-name", "Values": ["pending", "running", "stopping", "stopped"]},
            ]
        )
        instances = [item for reservation in response.get("Reservations", [])
                     for item in reservation.get("Instances", [])]
        if len(instances) > 1:
            raise ProvisionError(f"multiple managed instances found for user {self.cfg.user_id}")
        return instances[0] if instances else None

    def describe_instance(self, instance_id: str) -> Optional[dict]:
        if not instance_id:
            return None
        try:
            response = self.ec2.describe_instances(InstanceIds=[instance_id])
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "InvalidInstanceID.NotFound":
                return None
            raise
        reservations = response.get("Reservations", [])
        if not reservations or not reservations[0].get("Instances"):
            return None
        return reservations[0]["Instances"][0]

    def describe_volume(self, volume_id: str) -> Optional[dict]:
        response = self.ec2.describe_volumes(VolumeIds=[volume_id])
        volumes = response.get("Volumes", [])
        return volumes[0] if volumes else None

    def describe_subnet(self) -> Optional[dict]:
        try:
            response = self.ec2.describe_subnets(SubnetIds=[self.cfg.subnet_id])
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "InvalidSubnetID.NotFound":
                return None
            raise
        subnets = response.get("Subnets", [])
        return subnets[0] if subnets else None

    def describe_route_tables(self) -> list[dict]:
        response = self.ec2.describe_route_tables(
            Filters=[{"Name": "vpc-id", "Values": [self.cfg.vpc_id]}]
        )
        return response.get("RouteTables", [])

    def ami_id(self) -> str:
        response = self.ssm.get_parameter(Name=SSM_AMI_PARAMETER)
        value = response.get("Parameter", {}).get("Value", "")
        if not value:
            raise ProvisionError("SSM AL2023 AMI parameter is empty")
        return value

    def vpc_cidr(self) -> str:
        response = self.ec2.describe_vpcs(VpcIds=[self.cfg.vpc_id])
        vpcs = response.get("Vpcs", [])
        if not vpcs:
            raise ProvisionError(f"VPC not found: {self.cfg.vpc_id}")
        return vpcs[0].get("CidrBlock") or VPC_CIDR_DEFAULT

    def describe_rds_security_group(self) -> dict:
        group = self.describe_security_group(self.cfg.rds_sg_id)
        if group is None:
            raise ProvisionError(f"RDS security group not found: {self.cfg.rds_sg_id}")
        return group

    def create_key_pair(self, public_key: bytes, tags: list[dict]) -> dict:
        response = self.ec2.import_key_pair(
            KeyName=self.cfg.key_name,
            PublicKeyMaterial=public_key,
        )
        key_pair_id = response.get("KeyPairId")
        if key_pair_id:
            self.ec2.create_tags(Resources=[key_pair_id], Tags=tags)
        return response

    def create_security_group(self, description: str, tags: list[dict]) -> dict:
        response = self.ec2.create_security_group(
            GroupName=self.cfg.resource_name,
            Description=description,
            VpcId=self.cfg.vpc_id,
            TagSpecifications=[{"ResourceType": "security-group", "Tags": tags}],
        )
        return self.describe_security_group(response["GroupId"]) or {"GroupId": response["GroupId"]}

    def create_instance(self, *, ami_id: str, key_name: str, group_id: str, tags: list[dict]) -> dict:
        cfg = self.cfg
        response = self.ec2.run_instances(
            ImageId=ami_id,
            InstanceType=cfg.instance_type,
            KeyName=key_name,
            MinCount=1,
            MaxCount=1,
            NetworkInterfaces=[{
                "DeviceIndex": 0,
                "SubnetId": cfg.subnet_id,
                "Groups": [group_id],
                "AssociatePublicIpAddress": False,
            }],
            MetadataOptions={
                "HttpEndpoint": "enabled",
                "HttpTokens": "required",
                "HttpPutResponseHopLimit": 2,
            },
            HibernationOptions={"Configured": True},
            BlockDeviceMappings=[{
                "DeviceName": "/dev/xvda",
                "Ebs": {
                    "VolumeSize": cfg.volume_size,
                    "VolumeType": "gp3",
                    "Encrypted": True,
                    "DeleteOnTermination": True,
                },
            }],
            InstanceInitiatedShutdownBehavior="stop",
            TagSpecifications=[
                {"ResourceType": "instance", "Tags": tags},
                {"ResourceType": "volume", "Tags": tags},
                {"ResourceType": "network-interface", "Tags": tags},
            ],
        )
        return response["Instances"][0]


def _normalize_permissions(permissions: list[dict], direction: str) -> set[tuple]:
    rules = set()
    for permission in permissions or []:
        proto = permission.get("IpProtocol")
        from_port = permission.get("FromPort")
        to_port = permission.get("ToPort")
        for pair in permission.get("UserIdGroupPairs", []) or []:
            rules.add((proto, from_port, to_port, direction, "group", pair.get("GroupId")))
        for ip_range in permission.get("IpRanges", []) or []:
            rules.add((proto, from_port, to_port, direction, "cidr", ip_range.get("CidrIp")))
        for prefix in permission.get("PrefixListIds", []) or []:
            rules.add((proto, from_port, to_port, direction, "prefix", prefix.get("PrefixListId")))
    return rules


def _permission_for_rule(rule: tuple) -> dict:
    proto, from_port, to_port, _direction, kind, value = rule
    permission = {"IpProtocol": proto}
    if from_port is not None:
        permission["FromPort"] = from_port
    if to_port is not None:
        permission["ToPort"] = to_port
    if kind == "group":
        permission["UserIdGroupPairs"] = [{"GroupId": value}]
    elif kind == "cidr":
        permission["IpRanges"] = [{"CidrIp": value}]
    elif kind == "prefix":
        permission["PrefixListIds"] = [{"PrefixListId": value}]
    return permission


def _desired_sg_rules(cfg: ProvisionConfig, vpc_cidr: str) -> dict:
    ingress = {
        ("tcp", 8080, 8080, "ingress", "group", cfg.cp_sg_id),
        ("tcp", 22, 22, "ingress", "group", cfg.cp_sg_id),
    }
    egress = {
        ("tcp", 443, 443, "egress", "cidr", "0.0.0.0/0"),
        ("tcp", 53, 53, "egress", "cidr", vpc_cidr),
        ("udp", 53, 53, "egress", "cidr", vpc_cidr),
    }
    if cfg.mode == "developer":
        ingress.add(("tcp", 5432, 5432, "ingress", "group", cfg.rds_sg_id))
        egress.add(("tcp", 5432, 5432, "egress", "group", cfg.rds_sg_id))
    return {"ingress": ingress, "egress": egress}


def _sg_rule_diff(sg: dict, cfg: ProvisionConfig, vpc_cidr: str) -> dict:
    desired = _desired_sg_rules(cfg, vpc_cidr)
    current_ingress = _normalize_permissions(sg.get("IpPermissions", []), "ingress")
    current_egress = _normalize_permissions(sg.get("IpPermissionsEgress", []), "egress")
    return {
        "add_ingress": sorted(desired["ingress"] - current_ingress, key=str),
        "remove_ingress": sorted(current_ingress - desired["ingress"], key=str),
        "add_egress": sorted(desired["egress"] - current_egress, key=str),
        "remove_egress": sorted(current_egress - desired["egress"], key=str),
    }


def _rds_rule_present(group: dict, node_sg_id: str) -> bool:
    rules = _normalize_permissions(group.get("IpPermissions", []), "ingress")
    return ("tcp", 5432, 5432, "ingress", "group", node_sg_id) in rules


def _describe_rule(rule: tuple) -> str:
    proto, from_port, to_port, direction, kind, value = rule
    parts = [direction, proto]
    if from_port is not None:
        parts.append(f"{from_port}" if from_port == to_port else f"{from_port}-{to_port}")
    parts.append(f"{kind}:{value}")
    return " ".join(parts)


def _validate_existing_default_row(existing: Optional[dict]) -> None:
    """Fail closed when a default row already carries an endpoint without an instance id.

    Provisioning must never create a new instance and overwrite an endpoint that
    was configured manually or by an earlier partial registration. Only an empty
    default row, or a row already bound to an EC2 instance, may proceed.
    """
    if not existing or (existing.get("ec2_instance_id") or "").strip():
        return
    if (existing.get("vm_name") or "").strip() or (existing.get("work_dir") or "").strip() or (
        existing.get("ec2_region") or ""
    ).strip():
        raise ProvisionError(
            "vm_config default row has an existing SSH endpoint/work_dir/region without "
            "ec2_instance_id; refusing to create a new instance or overwrite the endpoint "
            "(register the instance or adopt it explicitly)"
        )


def _parse_endpoint(vm_name: str) -> tuple[str, int]:
    raw = (vm_name or "").strip()
    if raw.startswith("ssh:"):
        raw = raw[len("ssh:"):]
    if "@" in raw:
        _, raw = raw.split("@", 1)
    if ":" in raw:
        host, port_text = raw.rsplit(":", 1)
        if not port_text.isdigit():
            raise ProvisionError("vm_config default endpoint is malformed")
        port = int(port_text)
    else:
        host, port = raw, 22
    if not host or not 0 < port <= 65535:
        raise ProvisionError("vm_config default endpoint is malformed")
    return host.lower(), port


def _validate_endpoint(instance: dict, existing: Optional[dict]) -> None:
    _validate_existing_default_row(existing)
    if not existing or not existing.get("ec2_instance_id"):
        return
    if existing["ec2_instance_id"] != instance["InstanceId"]:
        raise ProvisionError("vm_config default row points to a different EC2 instance")
    vm_name = existing.get("vm_name") or ""
    if not vm_name:
        return
    host, port = _parse_endpoint(vm_name)
    instance_hosts = {
        str(instance.get(field) or "").lower()
        for field in ("PrivateIpAddress", "PrivateDnsName", "PublicIpAddress", "PublicDnsName")
    } - {""}
    tag_endpoint = _tag_map(instance.get("Tags", [])).get("y-agent:ssh-endpoint", "").lower()
    if (port == 22 and host in instance_hosts) or tag_endpoint == f"{host}:{port}":
        return
    raise ProvisionError("vm_config default endpoint does not match the registered EC2 instance")


def _subnet_nat_gateway(route_tables: list[dict], subnet_id: str) -> Optional[str]:
    """Return the NAT gateway id for the subnet's 0.0.0.0/0 route, if any."""
    associated = None
    main_table = None
    for table in route_tables or []:
        for association in table.get("Associations", []) or []:
            if association.get("SubnetId") == subnet_id:
                associated = table
                break
            if association.get("Main"):
                main_table = table
        if associated is not None:
            break
    table = associated or main_table
    if table is None:
        return None
    for route in table.get("Routes", []) or []:
        if route.get("DestinationCidrBlock") != "0.0.0.0/0":
            continue
        if route.get("State") not in (None, "active"):
            continue
        nat_gateway = route.get("NatGatewayId")
        if nat_gateway:
            return nat_gateway
    return None


def _validate_subnet_network(inventory: AwsInventory, cfg: ProvisionConfig) -> str:
    """Fail closed unless the configured subnet has NAT egress for a no-public-IP node."""
    subnet = inventory.describe_subnet()
    if subnet is None:
        raise ProvisionError(f"subnet {cfg.subnet_id} was not found in {cfg.region}")
    if subnet.get("VpcId") != cfg.vpc_id:
        raise ProvisionError(
            f"subnet {cfg.subnet_id} belongs to {subnet.get('VpcId')}, expected {cfg.vpc_id}"
        )
    nat_gateway = _subnet_nat_gateway(inventory.describe_route_tables(), cfg.subnet_id)
    if nat_gateway is None:
        raise ProvisionError(
            f"subnet {cfg.subnet_id} has no active NAT gateway route for 0.0.0.0/0; "
            "nodes have no public IP and need a private subnet with NAT egress"
        )
    return nat_gateway


def _validate_instance_template(inventory: AwsInventory, instance: dict, cfg: ProvisionConfig) -> list[str]:
    mismatches = []
    if instance.get("VpcId") != cfg.vpc_id:
        mismatches.append(f"vpc-id={instance.get('VpcId')} expected {cfg.vpc_id}")
    if instance.get("SubnetId") != cfg.subnet_id:
        mismatches.append(f"subnet-id={instance.get('SubnetId')} expected {cfg.subnet_id}")
    if instance.get("InstanceType") != cfg.instance_type:
        mismatches.append(f"instance-type={instance.get('InstanceType')} expected {cfg.instance_type}")
    if not (instance.get("HibernationOptions") or {}).get("Configured"):
        mismatches.append("hibernation is not configured")
    metadata = instance.get("MetadataOptions") or {}
    if metadata.get("HttpTokens") != "required":
        mismatches.append(f"IMDS HttpTokens={metadata.get('HttpTokens')} expected required")
    if instance.get("IamInstanceProfile"):
        mismatches.append("instance profile must be empty")
    if instance.get("PublicIpAddress"):
        mismatches.append("public IP is not allowed")
    root_device = instance.get("RootDeviceName") or "/dev/xvda"
    volume_id = ""
    for mapping in instance.get("BlockDeviceMappings", []) or []:
        if mapping.get("DeviceName") == root_device:
            volume_id = (mapping.get("Ebs") or {}).get("VolumeId", "")
            break
    if not volume_id:
        mismatches.append("root volume is missing")
    else:
        volume = inventory.describe_volume(volume_id)
        if volume is None:
            mismatches.append("root volume cannot be described")
        else:
            if not volume.get("Encrypted"):
                mismatches.append("root volume is not encrypted")
            if volume.get("VolumeType") != "gp3":
                mismatches.append(f"root volume type={volume.get('VolumeType')} expected gp3")
            if int(volume.get("Size") or 0) != cfg.volume_size:
                mismatches.append(f"root volume size={volume.get('Size')} expected {cfg.volume_size}")
    return mismatches


def _instance_host(instance: dict) -> str:
    host = instance.get("PrivateIpAddress") or ""
    if not host:
        raise ProvisionError(f"instance {instance.get('InstanceId')} has no private IP")
    return host


def _wait_instance_running(ec2, instance_id: str, deadline_seconds: float = 600.0) -> dict:
    deadline = time.monotonic() + deadline_seconds
    while time.monotonic() < deadline:
        try:
            response = ec2.describe_instances(InstanceIds=[instance_id])
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "InvalidInstanceID.NotFound":
                raise
            time.sleep(5)
            continue
        reservations = response.get("Reservations", []) or []
        instances = [
            item for reservation in reservations for item in reservation.get("Instances", []) or []
        ]
        if not instances:
            time.sleep(5)
            continue
        instance = instances[0]
        state = instance["State"]["Name"]
        if state == "running":
            return instance
        if state in ("terminated", "shutting-down"):
            raise ProvisionError(f"instance {instance_id} entered {state}")
        time.sleep(5)
    raise ProvisionError(f"instance {instance_id} did not become running within {int(deadline_seconds)}s")


def _local_key_public(key_path: Path) -> str:
    if not key_path.is_file():
        raise ProvisionError(f"local SSH key is missing: {key_path}")
    try:
        result = subprocess.run(
            ["ssh-keygen", "-y", "-f", str(key_path)],
            capture_output=True, text=True, check=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ProvisionError("cannot derive the public key from the local ed25519 key") from exc
    public = result.stdout.strip()
    if not public.startswith("ssh-ed25519 "):
        raise ProvisionError("local SSH key is not an ed25519 key")
    return public + "\n"


def _ensure_local_key(cfg: ProvisionConfig, actions: list[str]) -> bool:
    """Generate the local ed25519 key when missing. Returns True when generated."""
    key_path = cfg.key_path
    if key_path.is_file():
        _load_node_key(key_path)
        return False
    if cfg.dry_run:
        actions.append(f"generate local ed25519 key {key_path}")
        return True
    key_path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(key_path.parent, 0o700)
    try:
        subprocess.run(
            ["ssh-keygen", "-t", "ed25519", "-N", "", "-C", cfg.key_name, "-f", str(key_path)],
            capture_output=True, text=True, check=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ProvisionError("failed to generate the local ed25519 key") from exc
    os.chmod(key_path, 0o600)
    _load_node_key(key_path)
    _local_key_public(key_path)
    actions.append(f"generated local ed25519 key {key_path}")
    return True


def _check_key_pair(inventory: AwsInventory, cfg: ProvisionConfig,
                    actions: list[str]) -> Optional[dict]:
    keypair = inventory.find_key_pair()
    local_exists = cfg.key_path.is_file()
    if local_exists:
        _load_node_key(cfg.key_path)
        public_key = _local_key_public(cfg.key_path)
    else:
        public_key = ""
    if keypair is not None and not local_exists:
        raise ProvisionError(
            f"EC2 key pair {cfg.key_name} exists but the local private key {cfg.key_path} is missing"
        )
    tags = _tags(cfg, cfg.key_name)
    if keypair is None:
        if cfg.dry_run:
            if not local_exists:
                actions.append(f"generate local ed25519 key {cfg.key_path}")
            actions.append(f"import EC2 key pair {cfg.key_name} (ed25519)")
            return None
        if not local_exists:
            _ensure_local_key(cfg, actions)
            public_key = _local_key_public(cfg.key_path)
        actions.append(f"import EC2 key pair {cfg.key_name} (ed25519)")
        keypair = inventory.create_key_pair(public_key.encode("utf-8"), tags)
    else:
        key_type = keypair.get("KeyType")
        if key_type and key_type != "ed25519":
            raise ProvisionError(f"EC2 key pair {cfg.key_name} is {key_type}, expected ed25519")
        existing_tags = _tag_map(keypair.get("Tags", []))
        required = _tag_map(tags)
        missing = {key: value for key, value in required.items() if existing_tags.get(key) != value}
        if missing:
            actions.append(f"tag EC2 key pair {cfg.key_name}")
            if not cfg.dry_run:
                resource_id = keypair.get("KeyPairId") or cfg.key_name
                inventory.ec2.create_tags(
                    Resources=[resource_id],
                    Tags=[{"Key": key, "Value": value} for key, value in missing.items()],
                )
    return keypair


def _check_security_group(inventory: AwsInventory, cfg: ProvisionConfig,
                          actions: list[str], vpc_cidr: str) -> dict:
    sg = inventory.find_security_group()
    tags = _tags(cfg, cfg.resource_name)
    if sg is None:
        description = (
            f"y-agent {cfg.mode} node for user {cfg.user_id} (node {cfg.node_name})"
        )
        actions.append(f"create security group {cfg.resource_name} in {cfg.vpc_id}: {description}")
        if cfg.dry_run:
            sg = {
                "GroupId": "<new-security-group>",
                "GroupName": cfg.resource_name,
                "Tags": tags,
                "IpPermissions": [],
                "IpPermissionsEgress": [{
                    "IpProtocol": "-1",
                    "IpRanges": [{"CidrIp": "0.0.0.0/0"}],
                }],
            }
        else:
            sg = inventory.create_security_group(description, tags)
    else:
        existing_tags = _tag_map(sg.get("Tags", []))
        required = _tag_map(tags)
        missing = {key: value for key, value in required.items() if existing_tags.get(key) != value}
        if missing:
            actions.append(f"tag security group {sg['GroupId']}")
            if not cfg.dry_run:
                inventory.ec2.create_tags(
                    Resources=[sg["GroupId"]],
                    Tags=[{"Key": key, "Value": value} for key, value in missing.items()],
                )
    diff = _sg_rule_diff(sg, cfg, vpc_cidr)
    for direction, key in (("ingress", "add_ingress"), ("egress", "add_egress")):
        for rule in diff[key]:
            actions.append(f"add SG {direction} rule on {sg['GroupId']}: {_describe_rule(rule)}")
            if not cfg.dry_run:
                permission = _permission_for_rule(rule)
                if direction == "ingress":
                    inventory.ec2.authorize_security_group_ingress(
                        GroupId=sg["GroupId"], IpPermissions=[permission],
                    )
                else:
                    inventory.ec2.authorize_security_group_egress(
                        GroupId=sg["GroupId"], IpPermissions=[permission],
                    )
    for direction, key in (("ingress", "remove_ingress"), ("egress", "remove_egress")):
        for rule in diff[key]:
            actions.append(f"remove SG {direction} rule from {sg['GroupId']}: {_describe_rule(rule)}")
            if not cfg.dry_run:
                permission = _permission_for_rule(rule)
                if direction == "ingress":
                    inventory.ec2.revoke_security_group_ingress(
                        GroupId=sg["GroupId"], IpPermissions=[permission],
                    )
                else:
                    inventory.ec2.revoke_security_group_egress(
                        GroupId=sg["GroupId"], IpPermissions=[permission],
                    )
    if not cfg.dry_run:
        sg = inventory.describe_security_group(sg["GroupId"]) or sg
    return sg


def _check_rds_rules(inventory: AwsInventory, cfg: ProvisionConfig,
                     node_sg_id: str, actions: list[str]) -> None:
    rds_sg = inventory.describe_rds_security_group()
    present = _rds_rule_present(rds_sg, node_sg_id)
    if cfg.mode == "developer":
        if not present and node_sg_id != "<new-security-group>":
            actions.append(
                f"add RDS ingress rule tcp 5432 from {node_sg_id} on {rds_sg['GroupId']}"
            )
            if not cfg.dry_run:
                inventory.ec2.authorize_security_group_ingress(
                    GroupId=rds_sg["GroupId"],
                    IpPermissions=[{
                        "IpProtocol": "tcp",
                        "FromPort": 5432,
                        "ToPort": 5432,
                        "UserIdGroupPairs": [{
                            "GroupId": node_sg_id,
                            "Description": f"y-agent developer node SG {node_sg_id}",
                        }],
                    }],
                )
        elif node_sg_id == "<new-security-group>":
            actions.append(
                f"add RDS ingress rule tcp 5432 from the new node SG on {rds_sg['GroupId']}"
            )
    elif present:
        actions.append(f"remove RDS ingress rule tcp 5432 from {node_sg_id} on {rds_sg['GroupId']}")
        if not cfg.dry_run:
            inventory.ec2.revoke_security_group_ingress(
                GroupId=rds_sg["GroupId"],
                IpPermissions=[{
                    "IpProtocol": "tcp",
                    "FromPort": 5432,
                    "ToPort": 5432,
                    "UserIdGroupPairs": [{"GroupId": node_sg_id}],
                }],
            )


def _check_instance(inventory: AwsInventory, cfg: ProvisionConfig, existing: Optional[dict],
                    group_id: str, actions: list[str]) -> dict:
    instance = None
    if existing and existing.get("ec2_instance_id"):
        instance = inventory.describe_instance(existing["ec2_instance_id"])
        if instance is None:
            raise ProvisionError(
                f"registered default instance {existing['ec2_instance_id']} was not found in this account"
            )
        _validate_endpoint(instance, existing)
        tags = _tag_map(instance.get("Tags", []))
        required = _required_tag_map(cfg, cfg.resource_name)
        if (tags.get("y-agent:managed") != "true"
                or tags.get("y-agent:user") != str(cfg.user_id)
                or tags.get("y-agent:node") != cfg.node_name):
            raise ProvisionError(
                "vm_config default row instance is not managed by the provision workflow "
                f"(expected tags y-agent:managed=true, y-agent:user={cfg.user_id}, y-agent:node={cfg.node_name})"
            )
        mismatches = _validate_instance_template(inventory, instance, cfg)
        if mismatches:
            raise ProvisionError("existing instance does not match the node template: " + "; ".join(mismatches))
        actions.append(f"reuse instance {instance['InstanceId']}")
    else:
        instance = inventory.find_managed_instance()
        if instance is not None:
            actions.append(f"reuse tagged managed instance {instance['InstanceId']}")
        else:
            actions.append(
                f"create EC2 instance {cfg.instance_type} from AL2023 SSM AMI in {cfg.subnet_id}"
            )
            if cfg.dry_run:
                instance = {
                    "InstanceId": "<new-instance>",
                    "State": {"Name": "pending"},
                    "VpcId": cfg.vpc_id,
                    "InstanceType": cfg.instance_type,
                    "Tags": _tags(cfg, cfg.resource_name),
                }
            else:
                ami_id = inventory.ami_id()
                instance = inventory.create_instance(
                    ami_id=ami_id,
                    key_name=cfg.key_name,
                    group_id=group_id,
                    tags=_tags(cfg, cfg.resource_name),
                )
                instance = _wait_instance_running(inventory.ec2, instance["InstanceId"])

    if cfg.dry_run:
        if instance.get("State", {}).get("Name") in ("stopped", "stopping"):
            actions.append(f"start stopped instance {instance.get('InstanceId')}")
        if instance.get("InstanceId", "").startswith("<"):
            actions.append(f"wait for instance SSH through the control plane and tag {cfg.endpoint_tag}")
        return instance

    state = instance["State"]["Name"]
    if state in ("stopped", "stopping"):
        actions.append(f"start instance {instance['InstanceId']}")
        inventory.ec2.start_instances(InstanceIds=[instance["InstanceId"]])
        instance = _wait_instance_running(inventory.ec2, instance["InstanceId"])
    elif state != "running":
        instance = _wait_instance_running(inventory.ec2, instance["InstanceId"])
    host = _instance_host(instance)
    endpoint = f"{host}:22"
    current_tags = _tag_map(instance.get("Tags", []))
    required = _required_tag_map(cfg, cfg.resource_name)
    missing_tags = {key: value for key, value in required.items() if current_tags.get(key) != value}
    if current_tags.get(cfg.endpoint_tag) != endpoint:
        missing_tags[cfg.endpoint_tag] = endpoint
    if missing_tags:
        actions.append(f"reconcile instance tags on {instance['InstanceId']}")
        inventory.ec2.create_tags(
            Resources=[instance["InstanceId"]],
            Tags=[{"Key": key, "Value": value} for key, value in missing_tags.items()],
        )
    return instance


def _merge_node_env(existing_text: str, desired: dict[str, str],
                    forbidden: tuple[str, ...]) -> tuple[str, bool]:
    """Merge managed keys, preserve unknown keys, drop forbidden keys."""
    lines = existing_text.splitlines()
    preserved: list[str] = []
    indexed: dict[str, int] = {}
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            preserved.append(line)
            continue
        key = stripped.split("=", 1)[0].strip()
        if key in forbidden:
            continue
        if key in desired:
            indexed[key] = len(preserved)
            preserved.append(f"{key}={desired[key]}")
        else:
            preserved.append(line)
    for key, value in desired.items():
        if key not in indexed:
            preserved.append(f"{key}={value}")
    body = "\n".join(preserved).strip("\n") + "\n"
    return body, body != existing_text


def _file_service_signing_secret(control_plane_env: dict[str, str]) -> str:
    return (
        _env("FILE_SERVICE_SIGNING_SECRET")
        or _env("Y_AGENT_FILE_SERVICE_SIGNING_SECRET")
        or control_plane_env.get("Y_AGENT_FILE_SERVICE_SIGNING_SECRET", "")
        or control_plane_env.get("FILE_SERVICE_SIGNING_SECRET", "")
    )


def _desired_node_env(cfg: ProvisionConfig, control_plane_env: dict[str, str]) -> dict[str, str]:
    desired = {
        "Y_AGENT_HOME": WORKSPACE_LINK,
        "Y_AGENT_TIMEZONE": _env("Y_AGENT_TIMEZONE", "Asia/Shanghai"),
        "Y_AGENT_PHOTO_STORE_DIR": f"{WORKSPACE_LINK}/assets/photo-store",
    }
    signing_secret = _file_service_signing_secret(control_plane_env)
    if signing_secret:
        desired["Y_AGENT_FILE_SERVICE_SIGNING_SECRET"] = signing_secret
    if cfg.mode == "developer":
        for key in DEVELOPER_ENV_KEYS:
            value = _env(key) or control_plane_env.get(key, "")
            if value:
                desired[key] = value
        if not all(desired.get(key) for key in ("DATABASE_URL", "JWT_SECRET_KEY")):
            raise ProvisionError(
                "developer mode requires DATABASE_URL and JWT_SECRET_KEY on the maintainer host "
                "or the control plane"
            )
    return desired


def _read_control_plane_env(cp: paramiko.SSHClient) -> dict[str, str]:
    status, out, _ = _exec(
        cp,
        "if sudo -n test -f /etc/y-agent/control-plane.env; "
        "then sudo -n cat /etc/y-agent/control-plane.env; else exit 44; fi",
        timeout=15,
    )
    if status != 0:
        return {}
    values: dict[str, str] = {}
    for line in out.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def _assemble_kernel_archive() -> tuple[bytes, str]:
    from agent import agents_publish

    result = agents_publish.assemble(agents_publish.default_kernel_path())
    archive = result["archive"]
    return archive, agents_publish.sha256(archive)


def _sudoers_install_command() -> str:
    return (
        f"tmp=$(mktemp /tmp/y-agent-sudoers.XXXXXX) && "
        f"cat > \"$tmp\" && "
        f"chmod 0440 \"$tmp\" && sudo -n chown root:root \"$tmp\" && "
        f"sudo -n visudo -cf \"$tmp\" >/dev/null && "
        f"sudo -n install -d -m 0750 -o root -g root /etc/sudoers.d && "
        f"sudo -n install -m 0440 -o root -g root \"$tmp\" {SUDOERS_PATH} && "
        f"sudo -n rm -f \"$tmp\""
    )


def _initialize_node(cfg: ProvisionConfig, node: paramiko.SSHClient,
                     actions: list[str], control_plane_env: dict[str, str]) -> None:
    status, out, err = _exec(node, "sudo -n true")
    if status != 0:
        raise ProvisionError(
            "node user ec2-user has no passwordless sudo; cannot initialize "
            f"({(err or out).strip()[:120]})"
        )

    sudoers = f"{NODE_USER} ALL=(ALL) NOPASSWD: ALL\n".encode("utf-8")
    status, _, err = _exec(
        node,
        _sudoers_install_command(),
        input_bytes=sudoers,
    )
    if status != 0:
        raise ProvisionError(f"failed to install NOPASSWD sudo baseline: {err.strip()[:200]}")
    actions.append(f"configured NOPASSWD sudo ({SUDOERS_PATH})")

    workspace_cmd = (
        f"if [ -L {WORKSPACE_LINK} ] && [ \"$(readlink {WORKSPACE_LINK})\" = {NODE_HOME} ]; then exit 0; fi; "
        f"if [ -e {WORKSPACE_LINK} ] && [ ! -L {WORKSPACE_LINK} ]; then "
        f"echo {WORKSPACE_LINK} exists and is not the managed symlink >&2; exit 1; fi; "
        f"sudo -n install -d -o root -g root {WORKSPACE_PARENT} && "
        f"sudo -n ln -sfn {NODE_HOME} {WORKSPACE_LINK}"
    )
    status, _, err = _exec(node, workspace_cmd)
    if status != 0:
        raise ProvisionError(f"failed to prepare {WORKSPACE_LINK} symlink: {err.strip()[:200]}")
    actions.append(f"linked {WORKSPACE_LINK} -> {NODE_HOME}")

    status, _, err = _exec(
        node,
        "if ! command -v git >/dev/null 2>&1 || ! command -v rsync >/dev/null 2>&1; then "
        "sudo -n dnf install -y git rsync >/dev/null; fi",
        timeout=300,
    )
    if status != 0:
        raise ProvisionError(f"failed to install node base packages: {err.strip()[:200]}")

    status, _, err = _exec(
        node,
        "if [ ! -x \"$HOME/.local/bin/uv\" ]; then "
        "curl -LsSf https://astral.sh/uv/install.sh | sh >/dev/null 2>&1; fi; "
        "test -x \"$HOME/.local/bin/uv\"",
        timeout=300,
    )
    if status != 0:
        raise ProvisionError(f"failed to install uv on the node: {err.strip()[:200]}")

    repo_url = _env("Y_AGENT_REPO_URL", "https://github.com/luohy15/y-agent.git")
    clone_cmd = (
        f"mkdir -p {NODE_HOME}/code && "
        f"if [ ! -d {NODE_REPO_DIR}/.git ]; then "
        f"git clone {shlex.quote(repo_url)} {NODE_REPO_DIR}; fi && "
        f"git -C {NODE_REPO_DIR} fetch --prune origin && "
        f"if [ -n \"$(git -C {NODE_REPO_DIR} status --porcelain --untracked-files=no)\" ]; then "
        "echo node checkout has tracked changes >&2; exit 1; fi && "
        f"if ! git -C {NODE_REPO_DIR} cat-file -e {cfg.revision}^{{commit}} 2>/dev/null; then "
        f"git -C {NODE_REPO_DIR} fetch origin {cfg.revision}; fi && "
        f"git -C {NODE_REPO_DIR} checkout --detach {cfg.revision} && "
        f"git -C {NODE_REPO_DIR} rev-parse HEAD"
    )
    status, out, err = _exec(node, clone_cmd, timeout=600)
    if status != 0 or out.strip().splitlines()[-1:] != [cfg.revision]:
        raise ProvisionError(f"failed to check out node revision {cfg.revision}: {err.strip()[:200]}")
    status, _, err = _exec(
        node,
        f"printf '%s\\n' {cfg.revision} > {NODE_REPO_DIR}/REVISION",
    )
    if status != 0:
        raise ProvisionError(f"failed to write node REVISION: {err.strip()[:200]}")
    actions.append(f"checked out {NODE_REPO_DIR} at {cfg.revision}")

    desired_env = _desired_node_env(cfg, control_plane_env)
    env_path = f"{NODE_REPO_DIR}/.env"
    status, existing_env, _ = _exec(node, f"cat {env_path} 2>/dev/null || true")
    existing_text = existing_env if status == 0 else ""
    forbidden = FORBIDDEN_TENANT_ENV_KEYS if cfg.mode == "tenant" else ()
    merged, changed = _merge_node_env(existing_text, desired_env, forbidden)
    if changed:
        status, _, err = _exec(
            node,
            f"umask 077 && cat > {env_path} && chmod 0600 {env_path}",
            input_bytes=merged.encode("utf-8"),
        )
        if status != 0:
            raise ProvisionError(f"failed to write node .env: {err.strip()[:200]}")
        actions.append(f"wrote {env_path} (mode 0600, {len(desired_env)} managed keys)")
    else:
        actions.append(f"{env_path} already matches the node template")

    status, _, err = _exec(
        node,
        f"cd {NODE_REPO_DIR} && PATH=\"$HOME/.local/bin:$PATH\" uv sync --locked",
        timeout=900,
    )
    if status != 0:
        raise ProvisionError(f"uv sync --locked failed on the node: {err.strip()[-300:]}")
    actions.append("ran uv sync --locked")

    status, _, err = _exec(
        node,
        f"mkdir -p \"$HOME/.local/bin\" && "
        f"ln -sfn {NODE_REPO_DIR}/.venv/bin/y \"$HOME/.local/bin/y\"",
    )
    if status != 0:
        raise ProvisionError(f"failed to link the node CLI: {err.strip()[:200]}")
    actions.append(f"linked {NODE_USER} CLI at ~/.local/bin/y")

    data_mode = "signed" if cfg.mode == "tenant" else "database"
    status, _, err = _exec(
        node,
        f"cd {NODE_REPO_DIR} && "
        f"sudo -n env FILE_SERVICE_USER={NODE_USER} FILE_SERVICE_GROUP={NODE_USER} "
        f"FILE_SERVICE_DATA_MODE={data_mode} "
        f"scripts/file_service_install.sh install",
        timeout=300,
    )
    if status != 0:
        raise ProvisionError(
            f"file service install failed on the node: {err.strip()[-300:]}"
        )
    actions.append(f"installed/restarted {SERVICE_NAME} and sleep hook")

    archive, digest = _assemble_kernel_archive()
    from agent import agents_publish

    receiver = agents_publish.receiver_source()
    receive_cmd = (
        "python3 -I -c " + shlex.quote(receiver) + " --receive " + digest
    )
    status, out, err = _exec(node, receive_cmd, timeout=300, input_bytes=archive)
    if status != 0:
        raise ProvisionError(f"kernel install failed on the node: {(err or out).strip()[-300:]}")
    actions.append(f"installed kernel archive sha256={digest[:12]}")
    status, out, err = _exec(
        node,
        f"{KERNEL_DIR}/bin/compose-zones && {KERNEL_DIR}/bin/check-zones",
        timeout=120,
    )
    if status != 0:
        raise ProvisionError(f"kernel compose/check failed on the node: {(err or out).strip()[-300:]}")
    actions.append("composed and verified the node kernel view")

    _verify_node(cfg, node, actions)


def _verify_node(cfg: ProvisionConfig, node: paramiko.SSHClient, actions: list[str]) -> None:
    checks = {
        "file service active": f"systemctl is-active {SERVICE_NAME}",
        "file service health": "curl -fsS --max-time 5 http://127.0.0.1:8080/health",
        "passwordless sudo": "sudo -n true",
        "sleep hook": f"test -x {SLEEP_HOOK_PATH}",
        "unit installed": f"test -f /etc/systemd/system/{SERVICE_NAME}.service",
        "workspace symlink": f"test \"$(readlink {WORKSPACE_LINK})\" = {NODE_HOME}",
        "kernel view": f"test -f {KERNEL_DIR}/KERNEL.sha256 || test -f {WORKSPACE_LINK}/.agents-sync/KERNEL.sha256",
        "node checkout": f"test \"$(git -C {NODE_REPO_DIR} rev-parse HEAD)\" = {cfg.revision}",
        "node REVISION": f"test \"$(cat {NODE_REPO_DIR}/REVISION)\" = {cfg.revision}",
    }
    for label, command in checks.items():
        status, out, err = _exec(node, command, timeout=30)
        if status != 0:
            raise ProvisionError(f"node verification failed ({label}): {(err or out).strip()[:200]}")
    if cfg.mode == "tenant":
        status, out, _ = _exec(
            node,
            f"grep -E '^(DATABASE_URL|JWT_SECRET_KEY)=' {NODE_REPO_DIR}/.env 2>/dev/null || true",
        )
        if out.strip():
            raise ProvisionError("tenant node .env still contains DATABASE_URL or JWT_SECRET_KEY")
    actions.append("node readiness checks passed")


def _register_vm_config(cfg: ProvisionConfig, existing: Optional[dict], instance: dict,
                        actions: list[str]) -> None:
    if instance["InstanceId"].startswith("<"):
        actions.append(
            f"register vm_config default for user {cfg.user_id}: "
            f"ec2_instance_id=<new> ec2_region={cfg.region} endpoint=ssh:{NODE_USER}@<private-ip>:22"
        )
        return
    private_ip = _instance_host(instance)
    endpoint = f"ssh:{NODE_USER}@{private_ip}:22"
    actions.append(
        f"register vm_config default for user {cfg.user_id}: "
        f"ec2_instance_id={instance['InstanceId']} ec2_region={cfg.region} "
        f"endpoint={endpoint} key=ed25519(hidden)"
    )
    if cfg.dry_run:
        return
    key_text = cfg.key_path.read_text(encoding="utf-8")
    _load_node_key(cfg.key_path)
    from storage.entity.dto import VmConfig
    from storage.service import vm_config as vm_service

    config = VmConfig(
        name=DEFAULT_NODE,
        api_token=key_text,
        vm_name=endpoint,
        work_dir=NODE_HOME,
        ec2_instance_id=instance["InstanceId"],
        ec2_region=cfg.region,
        platform="linux",
        namespace=(existing or {}).get("namespace"),
        enabled=True,
        auth_mode=(existing or {}).get("auth_mode") or "relay",
        idle_guard=(existing or {}).get("idle_guard"),
        last_up=(existing or {}).get("last_up"),
        last_active_at=(existing or {}).get("last_active_at"),
    )
    vm_service.set_config(cfg.user_id, config)
    row = read_existing_config(cfg.user_id)
    if row is None or row.get("ec2_instance_id") != instance["InstanceId"]:
        raise ProvisionError("vm_config registration read-back failed")
    if not (row.get("vm_name") or "").startswith("ssh:"):
        raise ProvisionError("vm_config registration stored an empty SSH endpoint")


def _record_lifecycle_audit(cfg: ProvisionConfig, result: str, resource_ids: Optional[dict],
                            detail: Optional[str] = None) -> None:
    """Best-effort append-only audit when the S6 audit service is installed."""
    try:
        from storage.service import node_lifecycle_audit as audit_service
    except Exception:
        return
    actor = f"maintainer:{os.environ.get('USER', 'unknown')}"
    try:
        audit_service.record_event(
            actor=actor,
            user_id=cfg.user_id,
            node=cfg.node_name,
            action="provision",
            result=result,
            resource_ids=resource_ids or {},
            template_version=cfg.template_version,
            detail=detail,
        )
    except Exception:
        return


def _print_plan(actions: list[str], dry_run: bool) -> None:
    prefix = "[dry-run]" if dry_run else "[apply]"
    for action in actions:
        print(f"{prefix} {action}", flush=True)


def provision_node(
    user: str,
    *,
    dry_run: bool = False,
    mode: str = "tenant",
    revision: Optional[str] = None,
    region: Optional[str] = None,
    instance_type: Optional[str] = None,
    volume_size: Optional[int] = None,
) -> dict:
    """Plan (dry_run) or apply default-node provisioning for one user."""
    _prepare_environment()
    _ensure_database()
    if mode not in ("tenant", "developer"):
        raise ProvisionError("mode must be tenant or developer")
    user_id, user_label = resolve_target_user(user)
    cfg = ProvisionConfig(
        user_id=user_id,
        user_label=user_label,
        mode=mode,
        region=(region or _env("Y_AGENT_NODE_REGION", "us-east-1")).strip(),
        vpc_id=_env("Y_AGENT_NODE_VPC_ID", "vpc-04b58946c3617aa84"),
        subnet_id=_env("Y_AGENT_NODE_SUBNET_ID", DEFAULT_SUBNET_ID),
        cp_sg_id=_env("CONTROL_PLANE_SECURITY_GROUP_ID", "sg-05cf17b3bcf19da6b"),
        rds_sg_id=_env("Y_AGENT_NODE_RDS_SG_ID", "sg-0df5e0269f8d7513a"),
        instance_type=(instance_type or _env("Y_AGENT_NODE_INSTANCE_TYPE", "t3.small")).strip(),
        volume_size=int(volume_size or _env("Y_AGENT_NODE_VOLUME_SIZE", "32")),
        revision="",
        dry_run=dry_run,
    )
    existing = read_existing_config(user_id)
    _validate_existing_default_row(existing)
    inventory = AwsInventory(cfg)
    vpc_cidr = inventory.vpc_cidr()
    _validate_subnet_network(inventory, cfg)

    # Discover everything read-only before making any change.
    keypair = inventory.find_key_pair()
    local_key_exists = cfg.key_path.is_file()
    if keypair is not None and not local_key_exists:
        raise ProvisionError(
            f"EC2 key pair {cfg.key_name} exists but the local private key {cfg.key_path} is missing"
        )
    if local_key_exists:
        _load_node_key(cfg.key_path)
        _local_key_public(cfg.key_path)
    inventory.find_security_group()
    existing_instance = None
    if existing and existing.get("ec2_instance_id"):
        existing_instance = inventory.describe_instance(existing["ec2_instance_id"])
        if existing_instance is None:
            raise ProvisionError(
                f"registered default instance {existing['ec2_instance_id']} was not found in this account"
            )
        _validate_endpoint(existing_instance, existing)
        tags = _tag_map(existing_instance.get("Tags", []))
        if (tags.get("y-agent:managed") != "true"
                or tags.get("y-agent:user") != str(user_id)
                or tags.get("y-agent:node") != DEFAULT_NODE):
            raise ProvisionError(
                "vm_config default row instance is not managed by the provision workflow "
                f"(expected tags y-agent:managed=true, y-agent:user={user_id}, y-agent:node=default)"
            )
        mismatches = _validate_instance_template(inventory, existing_instance, cfg)
        if mismatches:
            raise ProvisionError(
                "existing instance does not match the node template: " + "; ".join(mismatches)
            )
    else:
        existing_instance = inventory.find_managed_instance()
        if existing_instance is not None:
            mismatches = _validate_instance_template(inventory, existing_instance, cfg)
            if mismatches:
                raise ProvisionError(
                    "existing managed instance does not match the node template: "
                    + "; ".join(mismatches)
                )
    if existing_instance is None:
        inventory.ami_id()

    cp = None
    if revision is None or not dry_run:
        cp = _open_control_plane(_control_plane_settings())
    try:
        cfg.revision = _resolve_revision(revision, cp)
        actions: list[str] = []
        _check_key_pair(inventory, cfg, actions)
        group = _check_security_group(inventory, cfg, actions, vpc_cidr)
        group_id = group["GroupId"]
        _check_rds_rules(inventory, cfg, group_id, actions)
        instance = _check_instance(inventory, cfg, existing, group_id, actions)
        control_plane_env = _read_control_plane_env(cp) if cp is not None else {}
        if not cfg.dry_run and cfg.mode == "tenant" and not _file_service_signing_secret(control_plane_env):
            raise ProvisionError(
                "tenant signed file service requires Y_AGENT_FILE_SERVICE_SIGNING_SECRET "
                "on the maintainer host or control plane"
            )
        _desired_node_env(cfg, control_plane_env)
        if cfg.dry_run:
            actions.append("initialize node over the control-plane SSH jump")
            actions.append("write node .env, checkout revision, uv sync --locked, install file service and sleep hook")
            actions.append("install/refresh the kernel archive and compose zones")
            actions.append("verify sudo, file-service health, sleep hook, and the node template")
            _register_vm_config(cfg, existing, instance, actions)
            _print_plan(actions, True)
            return {
                "dry_run": True,
                "user_id": user_id,
                "mode": cfg.mode,
                "region": cfg.region,
                "revision": cfg.revision,
                "actions": actions,
            }
        host = _instance_host(instance)
        resource_ids = {
            "ec2_instance_id": instance["InstanceId"],
            "security_group_ids": [group_id],
            "key_name": cfg.key_name,
        }
        try:
            node = _open_node_client(cp, host, cfg.key_path)
            try:
                _initialize_node(cfg, node, actions, control_plane_env)
            finally:
                node.close()
            _register_vm_config(cfg, existing, instance, actions)
            row = read_existing_config(user_id)
            if row and row.get("id") is not None:
                resource_ids["vm_config_id"] = row["id"]
            _record_lifecycle_audit(cfg, "succeeded", resource_ids)
        except Exception as exc:
            _record_lifecycle_audit(cfg, "failed", resource_ids, f"{type(exc).__name__}: {exc}")
            raise
        _print_plan(actions, False)
        return {
            "dry_run": False,
            "user_id": user_id,
            "mode": cfg.mode,
            "region": cfg.region,
            "revision": cfg.revision,
            "instance_id": instance["InstanceId"],
            "security_group_id": group_id,
            "key_name": cfg.key_name,
            "vm_config_id": resource_ids.get("vm_config_id"),
            "actions": actions,
        }
    finally:
        if cp is not None:
            cp.close()


def main(argv: Optional[list[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description="Provision or reconcile a user's default EC2 execution node.",
    )
    parser.add_argument("user", help="internal user id, public user id, or email")
    parser.add_argument("--dry-run", action="store_true", help="read-only plan; no AWS/DB/node writes")
    parser.add_argument("--mode", choices=["tenant", "developer"], default="tenant")
    parser.add_argument("--revision", help="full 40-hex node code SHA (default: control-plane REVISION)")
    parser.add_argument("--region", default=None)
    parser.add_argument("--instance-type", default=None)
    parser.add_argument("--volume-size", type=int, default=None)
    args = parser.parse_args(argv)
    try:
        result = provision_node(
            args.user,
            dry_run=args.dry_run,
            mode=args.mode,
            revision=args.revision,
            region=args.region,
            instance_type=args.instance_type,
            volume_size=args.volume_size,
        )
    except ProvisionError as exc:
        print(f"ERROR: {exc}")
        return 1
    status = "planned" if result.get("dry_run") else "provisioned"
    print(
        f"status={status} user_id={result['user_id']} mode={result['mode']} "
        f"revision={result['revision']}"
    )
    return 0
