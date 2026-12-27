"""User service."""

import os
import threading
import time
from storage.repository.user import (
    get_or_create_user,
    get_user_by_id,
    list_users as repo_list_users,
)

_MAINTAINER_CACHE_TTL_SECONDS = 60.0
_maintainer_id_cache_lock = threading.Lock()
_maintainer_id_cache: dict[str, tuple[float, int]] = {}


def _clear_maintainer_cache() -> None:
    """Clear the process-local module maintainer ID cache (for test isolation)."""
    with _maintainer_id_cache_lock:
        _maintainer_id_cache.clear()


def list_users():
    return repo_list_users()

def get_cli_user_id() -> int:
    """Resolve the configured string user_id to the integer user.id PK."""
    env_val = os.getenv("Y_USER_ID_DEV", os.getenv("Y_USER_ID"))
    if env_val is not None:
        return int(env_val)
    return get_default_user_id()

def get_default_user_id() -> int:
    """Get the default user ID, creating a default user if necessary."""
    user = get_or_create_user("default")
    return user.id


def is_admin(user_id: int) -> bool:
    """Only a live user explicitly marked as admin has admin access."""
    user = get_user_by_id(user_id)
    return user is not None and user.is_admin is True


def get_live_public_user_id(internal_id):
    """Map an authenticated internal PK to the live public user_id.

    Production JWTs carry UserEntity.id. Upload staging keys and owner
    lookup use UserEntity.user_id. Do not stringify the integer; a missing
    or deleted user returns None.
    """
    if type(internal_id) is not int:
        return None
    user = get_user_by_id(internal_id)
    return user.user_id if user else None


def get_internal_user_id_by_public_id(public_id: str):
    """Resolve a live public user_id to its internal PK, or None."""
    from storage.repository.user import get_user_by_user_id

    user = get_user_by_user_id(public_id)
    return user.id if user is not None and user.id is not None else None


def get_module_maintainer_user_id():
    """Resolve the configured module maintainer's public ID to its internal ID."""
    configured = os.environ.get("Y_AGENT_MODULE_MAINTAINER_USER_ID", "").strip()
    if not configured:
        return None
    now = time.monotonic()
    with _maintainer_id_cache_lock:
        cached = _maintainer_id_cache.get(configured)
        if cached is not None and now - cached[0] < _MAINTAINER_CACHE_TTL_SECONDS:
            return cached[1]
    from storage.repository.user import get_user_by_user_id

    user = get_user_by_user_id(configured)
    if user and user.id is not None:
        with _maintainer_id_cache_lock:
            _maintainer_id_cache[configured] = (time.monotonic(), user.id)
        return user.id
    return None
