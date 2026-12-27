"""Node lifecycle audit service (todo 5124 S6).

Validates and records append-only lifecycle events. Keys, tokens and
credentials must never reach the audit table, so resource ids are restricted
to short scalar identifiers and every recorded string is screened for secret
shapes before the insert.
"""

import re
from typing import Dict, List, Optional

from storage.repository import node_lifecycle_audit as audit_repo

ACTIONS = frozenset({
    "provision",
    "register",
    "upgrade",
    "rollback",
    "disable",
    "enable",
    "health",
    "quota",
    "destroy",
})
RESULTS = frozenset({"succeeded", "failed", "refused", "skipped"})

MAX_ACTOR_LENGTH = 128
MAX_NODE_LENGTH = 64
MAX_TEMPLATE_VERSION_LENGTH = 128
MAX_DETAIL_LENGTH = 1000
MAX_RESOURCE_VALUE_LENGTH = 512
_RESOURCE_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_FORBIDDEN_KEY_RE = re.compile(
    r"(token|secret|password|credential|private|database_url|jwt|api_key|provider_key)"
)
_SECRET_VALUE_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"BEGIN [A-Z ]*PRIVATE KEY"),
    re.compile(r"postgres(?:ql)?(?:\+\w+)?://", re.IGNORECASE),
    re.compile(r"(?:database_url|jwt_secret_key|api_token|password|secret)\s*=", re.IGNORECASE),
    re.compile(r"authorization:\s*bearer", re.IGNORECASE),
    re.compile(r"ssh-(?:rsa|ed25519)\s+AAAA", re.IGNORECASE),
)


class AuditValidationError(ValueError):
    """An audit event field would store malformed or secret-shaped data."""


def _clean_scalar(value) -> str:
    text = str(value)
    if not text or len(text) > MAX_RESOURCE_VALUE_LENGTH or any(ch in text for ch in "\r\n"):
        raise AuditValidationError("resource id value is malformed")
    if any(pattern.search(text) for pattern in _SECRET_VALUE_PATTERNS):
        raise AuditValidationError("resource id value looks like a credential")
    return text


def _clean_value(value):
    if isinstance(value, (list, tuple)):
        return [_clean_value(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _clean_value(v) for k, v in value.items()}
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (int, float)):
        return value
    return _clean_scalar(value)


def sanitize_resource_ids(resource_ids: Optional[Dict]) -> Dict:
    if resource_ids is None:
        return {}
    if not isinstance(resource_ids, dict):
        raise AuditValidationError("resource_ids must be a mapping")
    clean: Dict = {}
    for key, value in resource_ids.items():
        if not isinstance(key, str) or not _RESOURCE_KEY_RE.match(key):
            raise AuditValidationError(f"invalid resource id key: {key!r}")
        if _FORBIDDEN_KEY_RE.search(key):
            raise AuditValidationError(f"credential-shaped resource id key: {key!r}")
        if value is None:
            continue
        clean[key] = _clean_value(value)
    return clean


def sanitize_detail(detail: Optional[str]) -> Optional[str]:
    if detail is None:
        return None
    if not isinstance(detail, str):
        raise AuditValidationError("detail must be a string")
    text = " ".join(detail.split())
    if any(pattern.search(text) for pattern in _SECRET_VALUE_PATTERNS):
        raise AuditValidationError("detail looks like it contains a credential")
    if len(text) > MAX_DETAIL_LENGTH:
        text = text[:MAX_DETAIL_LENGTH]
    return text or None


def _require_text(name: str, value, max_length: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AuditValidationError(f"{name} must be a non-empty string")
    text = value.strip()
    if len(text) > max_length or any(ch in text for ch in "\r\n"):
        raise AuditValidationError(f"{name} is malformed")
    if any(pattern.search(text) for pattern in _SECRET_VALUE_PATTERNS):
        raise AuditValidationError(f"{name} looks like a credential")
    return text


def record_event(
    *,
    actor: str,
    user_id: int,
    node: str = "default",
    action: str,
    result: str,
    resource_ids: Optional[Dict] = None,
    template_version: Optional[str] = None,
    detail: Optional[str] = None,
) -> Dict:
    if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id <= 0:
        raise AuditValidationError("user_id must be a positive internal user id")
    if action not in ACTIONS:
        raise AuditValidationError(f"unknown audit action: {action!r}")
    if result not in RESULTS:
        raise AuditValidationError(f"unknown audit result: {result!r}")
    clean_actor = _require_text("actor", actor, MAX_ACTOR_LENGTH)
    clean_node = _require_text("node", node, MAX_NODE_LENGTH)
    clean_template = None
    if template_version is not None:
        clean_template = _require_text("template_version", template_version, MAX_TEMPLATE_VERSION_LENGTH)
    return audit_repo.insert_event(
        actor=clean_actor,
        user_id=user_id,
        node=clean_node,
        action=action,
        result=result,
        resource_ids=sanitize_resource_ids(resource_ids),
        template_version=clean_template,
        detail=sanitize_detail(detail),
    )


def list_events(
    *,
    user_id: Optional[int] = None,
    node: Optional[str] = None,
    action: Optional[str] = None,
    limit: int = 100,
) -> List[Dict]:
    try:
        bounded = max(1, min(int(limit), 500))
    except (TypeError, ValueError):
        bounded = 100
    return audit_repo.list_events(user_id=user_id, node=node, action=action, limit=bounded)


def latest_event(user_id: int, node: str = "default", action: str = "destroy") -> Optional[Dict]:
    return audit_repo.latest_event(user_id, node, action)
