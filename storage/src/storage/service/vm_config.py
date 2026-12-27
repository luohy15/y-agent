"""VM configuration service.

`vm_config` rows are the execution-node registry (todo 4204). `default` is the
orchestrator and the SSH jump anchor; every other row is a chat-only node
dialed through it.
"""

import re
import time
from typing import List, Optional
from storage.entity.dto import VmConfig
from storage.repository import vm_config as vm_repo


DEFAULT_NODE = "default"
NODE_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
NODE_PLATFORMS = frozenset({"linux", "darwin"})
NODE_NAMESPACE_PATTERN = re.compile(r"[a-z][a-z0-9_-]{0,63}")
RETIRED_NODE_NAMESPACES = frozenset({"personal", "work"})
NODE_AUTH_MODES = frozenset({"relay", "subscription"})
# Temporary switch (todo 4992): while False, only the default node accepts new
# or resumed chats. Node registration, listing, SSH control, and existing
# launch/monitor/stop paths stay in place so the feature can be re-enabled.
NON_DEFAULT_CHAT_DISPATCH_ENABLED = False


class NodeError(ValueError):
    """Base for execution-node resolution and registry errors."""


def touch_activity(*configs):
    ids = {config.id for config in configs if config.id}
    if ids:
        vm_repo.touch_activity(ids, int(time.time()))


def idle_stop_action(config):
    return f"node-idle-stop:{config.ec2_region}:{config.ec2_instance_id}"


def preserve_ec2(config, existing, provided):
    for field in ("ec2_instance_id", "ec2_region"):
        if field not in provided and existing:
            setattr(config, field, getattr(existing, field))
    if bool(config.ec2_instance_id) != bool(config.ec2_region):
        raise InvalidNode("EC2 instance ID and region must be configured together")


class UnknownNode(NodeError):
    """No vm_config row owns this node name."""


class NodeDisabled(NodeError):
    """The node exists but is soft-disabled for new chats."""


class ChatDispatchDisabled(NodeDisabled):
    """Non-default node chat dispatch is temporarily disabled."""


class NodeProtected(NodeError):
    """The default node cannot be edited, disabled, or deleted."""


class NodeInUse(NodeError):
    """A chat still pins this node, so deleting it would orphan the snapshot."""


class InvalidNode(NodeError):
    """Malformed node name or metadata."""


def normalize_node_name(name: Optional[str]) -> str:
    """NULL, empty, and the legacy `ec2` id all mean the default node."""
    if name is None or name == "" or name == "ec2":
        return DEFAULT_NODE
    return name


def ensure_chat_dispatch_allowed(name: Optional[str]) -> str:
    """Return the normalized node name or reject chat dispatch to non-default nodes.

    Pure function with no database access. While the temporary switch is off,
    only the default node (NULL, empty, and the legacy `ec2` id) accepts new or
    resumed chat turns.
    """
    canonical = normalize_node_name(name)
    if not NON_DEFAULT_CHAT_DISPATCH_ENABLED and canonical != DEFAULT_NODE:
        raise ChatDispatchDisabled(
            f"chat dispatch to node '{canonical}' is temporarily disabled; "
            "only the default node accepts chats"
        )
    return canonical


def validate_node_name(name: str) -> str:
    if not isinstance(name, str) or not NODE_NAME_PATTERN.match(name):
        raise InvalidNode(f"invalid node name: {name!r}")
    return name


def validate_node_namespace(value: Optional[str]) -> Optional[str]:
    """Normalize the retired legacy ``vm_config.namespace`` label.

    The column and field stay nullable for existing rows and old clients, but
    the label no longer selects published files (todo 4836). Empty and
    ``default`` still normalize to NULL. Other values keep the database CHECK
    constraint shape (``migration/4235_vm_config_namespace.sql``) so legacy
    tokens such as ``tenant-base`` stay writable and bad input is a 422 rather
    than a constraint error.
    """
    if value is None or value == "" or value == "default":
        return None
    if not isinstance(value, str) or not NODE_NAMESPACE_PATTERN.fullmatch(value):
        raise InvalidNode("namespace must be a namespace token")
    if value in RETIRED_NODE_NAMESPACES:
        raise InvalidNode("namespace personal/work is retired")
    return value


def resolve_node(user_id: int, name: Optional[str], *, allow_disabled: bool = False) -> VmConfig:
    """Strictly resolve one owned node row. No default or work-dir fallback.

    Unknown and disabled rows raise instead of substituting another machine:
    a caller that asked for a node must never silently land on the orchestrator.
    """
    canonical = normalize_node_name(name)
    config = vm_repo.get_config(user_id, canonical)
    if config is None:
        raise UnknownNode(f"unknown node: {canonical}")
    if not config.enabled and not allow_disabled:
        raise NodeDisabled(f"node is disabled: {canonical}")
    return config


def list_configs(user_id: int) -> List[VmConfig]:
    """All owned rows, default first, then name order."""
    return sorted(
        vm_repo.list_configs(user_id),
        key=lambda config: (config.name != DEFAULT_NODE, config.name),
    )


def list_user_ids_with_config(name: str = "default") -> List[int]:
    return vm_repo.list_user_ids_with_config(name)


def get_config(user_id: int, name: str = "default") -> Optional[VmConfig]:
    return vm_repo.get_config(user_id, name)


def get_ec2_instance_id(user_id: int, name: str = "default") -> Optional[str]:
    """Plaintext instance id for node-side request binding (no tenant key needed)."""
    return vm_repo.get_ec2_instance_id(user_id, name)


def validate_idle_guard(value: Optional[list]) -> Optional[list]:
    """The idle-stop guard is an argv list, never a shell string (todo 4754).

    An empty list is how an explicit clear arrives, so it is stored NULL: the
    sweep then runs no guard instead of an empty command.
    """
    if value is None or value == [] or value == "":
        return None
    if not isinstance(value, list) or not all(isinstance(part, str) and part for part in value):
        raise InvalidNode("idle_guard must be a list of argv strings")
    return list(value)


def set_config(user_id: int, config: VmConfig) -> VmConfig:
    config.namespace = validate_node_namespace(config.namespace)
    config.idle_guard = validate_idle_guard(config.idle_guard)
    return vm_repo.set_config(user_id, config)


def assign_auth_mode(config: VmConfig, existing: Optional[VmConfig], *, provided: bool) -> None:
    """Keep an omitted auth mode. A new row with none given defaults to relay.

    NULL stays NULL on an update that does not mention the field: launch treats
    NULL as relay. An explicit value must be in ``NODE_AUTH_MODES``.
    """
    if not provided:
        config.auth_mode = existing.auth_mode if existing is not None else "relay"
        return
    if config.auth_mode not in NODE_AUTH_MODES:
        raise InvalidNode(f"auth_mode must be one of {sorted(NODE_AUTH_MODES)}")


def set_node(user_id: int, config: VmConfig, *, api_token_provided: bool = True,
             enabled_provided: bool = True, auth_mode_provided: bool = False,
             idle_guard_provided: bool = True, namespace_provided: bool = True,
             ec2_fields=("ec2_instance_id", "ec2_region")) -> VmConfig:
    """Create or update a non-default node.

    An omitted key inherits the default node's key (empty `api_token`), and an
    update that leaves the key out keeps the stored one. An omitted `enabled`
    keeps the stored value, so `y node add` does not re-enable a disabled node.
    An omitted `auth_mode` keeps the stored value; a new row defaults to relay.
    An omitted `idle_guard` keeps the stored one; an explicit empty list clears
    it (todo 4754). An omitted `namespace` keeps the stored legacy label; the
    label no longer selects published files (todo 4836).
    """
    canonical = validate_node_name(normalize_node_name(config.name))
    if canonical == DEFAULT_NODE:
        raise NodeProtected("refusing to edit the default node; it is the orchestrator")
    if config.platform not in (None, "") and config.platform not in NODE_PLATFORMS:
        raise InvalidNode(f"platform must be one of {sorted(NODE_PLATFORMS)}")

    config.name = canonical
    config.platform = config.platform or None
    existing = vm_repo.get_config(user_id, canonical)
    preserve_ec2(config, existing, ec2_fields)
    if not api_token_provided:
        config.api_token = existing.api_token if existing else ""
    if not enabled_provided:
        config.enabled = existing.enabled if existing else True
    assign_auth_mode(config, existing, provided=auth_mode_provided)
    if not idle_guard_provided:
        config.idle_guard = existing.idle_guard if existing else None
    if not namespace_provided:
        config.namespace = existing.namespace if existing else None
    return set_config(user_id, config)


def set_enabled(user_id: int, name: str, enabled: bool) -> VmConfig:
    canonical = normalize_node_name(name)
    if canonical == DEFAULT_NODE:
        raise NodeProtected("the default node cannot be disabled or enabled")
    config = vm_repo.set_enabled(user_id, canonical, enabled)
    if config is None:
        raise UnknownNode(f"unknown node: {canonical}")
    return config


def delete_node(user_id: int, name: str) -> bool:
    canonical = normalize_node_name(name)
    if canonical == DEFAULT_NODE:
        raise NodeProtected("the default node cannot be deleted")
    from storage.repository import chat as chat_repo

    if chat_repo.count_chats_with_execution_target(user_id, canonical):
        raise NodeInUse(f"node is still pinned by a chat: {canonical}")
    return vm_repo.delete_config(user_id, canonical)


def get_config_by_work_dir(user_id: int, work_dir: str) -> Optional[VmConfig]:
    return vm_repo.get_config_by_work_dir(user_id, work_dir)


def update_last_up(user_id: int, name: str, last_up: int) -> None:
    vm_repo.update_last_up(user_id, name, last_up)


def update_last_up_by_id(config_id: int, last_up: int) -> None:
    vm_repo.update_last_up_by_id(config_id, last_up)


def delete_config(user_id: int, name: str = "default") -> bool:
    return vm_repo.delete_config(user_id, name)
