"""Server-side OpenCode Go subscription usage read (todo 4893).

OpenCode Go exposes one subscription account through
`GET https://opencode.ai/inference/go/v1/usage` with the same API key the bot
route already uses. Unlike the vendor-login subscription readers (Codex, Grok,
agy) this read needs no VM: the key lives in the bot route, so the worker
probes it directly. Only a short non-secret key fingerprint is stored as
`account_id`; the key itself never reaches logs, observations or responses.

The usage payload has three meters, `rolling` (5-hour), `weekly` and `monthly`.
They normalize to `five_hour`, `one_week` and `monthly`. A non-`ok` status or
a percent at 100 marks `limit_reached`; a malformed payload, 401/403 or a
transport failure becomes an unavailable provider row with a closed error
code and no fabricated zero window.
"""

from datetime import datetime
from loguru import logger

from storage.dto.bot import stored_routes_of
from storage.service import bot_config as bot_service
from storage.service.subscription_quota import (
    OPENCODE_PROVIDER,
    OPENCODE_READER,
    key_fingerprint,
)
from storage.util import get_utc_iso8601_timestamp

USAGE_URL = "https://opencode.ai/inference/go/v1/usage"
REQUEST_TIMEOUT_SECONDS = 10.0

_WINDOW_KEYS = (
    ("rolling", "five_hour"),
    ("weekly", "one_week"),
    ("monthly", "monthly"),
)

ERROR_ORIGIN = "opencode_usage_api"
ERROR_REAUTH_REQUIRED = "reauth_required"
ERROR_TRANSPORT = "transport_error"
ERROR_PARSE_FAILED = "parse_failed"


def _usage_windows(payload):
    if not isinstance(payload, dict):
        raise ValueError("payload is not an object")
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        raise ValueError("missing usage object")
    windows = {}
    limit_reached = False
    for source_key, window_kind in _WINDOW_KEYS:
        raw = usage.get(source_key)
        if not isinstance(raw, dict):
            raise ValueError(f"missing {source_key} window")
        status = raw.get("status")
        if not isinstance(status, str) or not status.strip():
            raise ValueError(f"invalid {source_key} status")
        percent = raw.get("percent")
        if isinstance(percent, bool) or not isinstance(percent, (int, float)):
            raise ValueError(f"invalid {source_key} percent")
        used = float(percent)
        if not 0 <= used <= 100:
            raise ValueError(f"out-of-range {source_key} percent")
        resets_at = raw.get("resetsAt")
        if not isinstance(resets_at, str) or not resets_at.strip():
            raise ValueError(f"invalid {source_key} resetsAt")
        try:
            datetime.fromisoformat(resets_at.strip().replace("Z", "+00:00"))
        except ValueError:
            raise ValueError(f"invalid {source_key} resetsAt timestamp") from None
        windows[window_kind] = {
            "used_percent": used,
            "reset_at": resets_at.strip(),
        }
        if status.strip().lower() != "ok" or used >= 100:
            limit_reached = True
    return windows, limit_reached


def parse_usage_payload(payload) -> dict:
    """Normalize the OpenCode Go payload into windows + limit_reached or raise."""
    windows, limit_reached = _usage_windows(payload)
    return {"windows": windows, "limit_reached": limit_reached}


def _available_item(fingerprint: str, parsed: dict, observed_at: str) -> dict:
    return {
        "backend": OPENCODE_READER,
        "provider": OPENCODE_PROVIDER,
        "account_id": fingerprint,
        "account_name": None,
        "observed_at": observed_at,
        "source": OPENCODE_READER,
        "availability": "available",
        "error": None,
        "windows": parsed["windows"],
        "limit_reached": parsed["limit_reached"],
    }


def _unavailable_item(fingerprint: str, observed_at: str, error: str) -> dict:
    return {
        "backend": OPENCODE_READER,
        "provider": OPENCODE_PROVIDER,
        "account_id": fingerprint,
        "account_name": None,
        "observed_at": observed_at,
        "source": OPENCODE_READER,
        "availability": "unavailable",
        "error": error,
        "windows": {},
        "limit_reached": None,
    }


def normalize_usage_response(fingerprint: str, status_code: int, payload, *,
                             observed_at: str | None = None) -> tuple[dict, dict | None]:
    """Turn one HTTP result into a provider item and optional error entry.

    Pure: no I/O and no key material involved beyond the caller's fingerprint.
    """
    observed_at = observed_at or get_utc_iso8601_timestamp()
    error = None
    if status_code in (401, 403):
        error = ERROR_REAUTH_REQUIRED
    elif status_code != 200:
        error = ERROR_TRANSPORT
    else:
        try:
            parsed = parse_usage_payload(payload)
        except ValueError:
            error = ERROR_PARSE_FAILED
        else:
            return _available_item(fingerprint, parsed, observed_at), None
    return (
        _unavailable_item(fingerprint, observed_at, error),
        {"origin": ERROR_ORIGIN, "error": error},
    )


def discover_keys(user_id: int) -> list[tuple[str, str]]:
    """Distinct OpenCode route keys across this user's enabled bots.

    Returns `(fingerprint, api_key)` pairs in first-seen order. The fingerprint
    deduplicates bots sharing one account without exposing the key.
    """
    seen = set()
    keys = []
    for config in bot_service.list_configs(user_id):
        if not getattr(config, "enabled", True):
            continue
        for route in stored_routes_of(config) or []:
            if route.get("provider") != OPENCODE_PROVIDER:
                continue
            key = (route.get("api_key") or "").strip()
            if not key:
                continue
            fingerprint = key_fingerprint(key)
            if fingerprint in seen:
                continue
            seen.add(fingerprint)
            keys.append((fingerprint, key))
    return keys


def _headers(api_key: str) -> dict:
    return {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
    }


def probe_key(api_key: str, *, client=None, fingerprint: str | None = None) -> tuple[dict, dict | None]:
    """Read one key's usage endpoint and normalize the result."""
    import httpx

    fingerprint = fingerprint or key_fingerprint(api_key)
    observed_at = get_utc_iso8601_timestamp()
    status_code = 0
    payload = None
    try:
        if client is not None:
            response = client.get(USAGE_URL, headers=_headers(api_key))
        else:
            with httpx.Client(timeout=REQUEST_TIMEOUT_SECONDS) as own:
                response = own.get(USAGE_URL, headers=_headers(api_key))
        status_code = response.status_code
        if status_code == 200:
            payload = response.json()
    except httpx.HTTPError:
        status_code = 0
    except ValueError:
        payload = None
    return normalize_usage_response(
        fingerprint, status_code, payload, observed_at=observed_at,
    )


def probe_user_usage(user_id: int, *, client=None) -> dict:
    """Normalized `{"providers": [...], "errors": [...]}` for one user.

    Every distinct OpenCode key on the enabled bots is probed once. A failed
    key becomes an unavailable `opencode` provider row; the key never appears
    in the envelope or logs.
    """
    import httpx

    keys = discover_keys(user_id)
    if not keys:
        return {"providers": [], "errors": []}
    providers = []
    errors = []
    own_client = None
    if client is None:
        own_client = httpx.Client(timeout=REQUEST_TIMEOUT_SECONDS)
        client = own_client
    try:
        for fingerprint, api_key in keys:
            try:
                item, error = probe_key(api_key, client=client, fingerprint=fingerprint)
            except Exception as exc:
                logger.warning(
                    "opencode usage probe failed for account {}: {}",
                    fingerprint, type(exc).__name__,
                )
                observed_at = get_utc_iso8601_timestamp()
                item = _unavailable_item(fingerprint, observed_at, ERROR_TRANSPORT)
                error = {"origin": ERROR_ORIGIN, "error": ERROR_TRANSPORT}
            providers.append(item)
            if error is not None:
                errors.append(error)
    finally:
        if own_client is not None:
            own_client.close()
    return {"providers": providers, "errors": errors}
