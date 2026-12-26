"""Server-side Vercel AI Gateway Token Pass usage read (todo 4906).

Vercel AI Gateway exposes the Token Pass monthly allowance through
`GET https://ai-gateway.vercel.sh/v1/credits` with the same API key the bot
route already uses. Like the OpenCode Go reader this needs no VM: the key
lives in the bot route, so the worker probes it directly. Only a short
non-secret key fingerprint is stored as `account_id`; the key itself never
reaches logs, observations or responses.

The payload carries one monthly `token_pass` allowance (`granted`,
`remaining`, `resets_at`). Token Pass Plus reports no five-hour window
(`window` is null); a `window` object carrying the same fields normalizes to
`five_hour`. A non-positive remaining amount marks `limit_reached`; a
malformed payload, 401/403 or a transport failure becomes an unavailable
provider row with a closed error code and no fabricated zero window.
"""

import math
from datetime import datetime

from loguru import logger

from storage.dto.bot import stored_routes_of
from storage.service import bot_config as bot_service
from storage.service.subscription_quota import key_fingerprint
from storage.util import get_utc_iso8601_timestamp

VERCEL_PROVIDER = "vercel"
VERCEL_READER = "vercel"
SOURCE = "vercel_usage_api"
USAGE_URL = "https://ai-gateway.vercel.sh/v1/credits"
REQUEST_TIMEOUT_SECONDS = 10.0

ERROR_ORIGIN = SOURCE
ERROR_REAUTH_REQUIRED = "reauth_required"
ERROR_TRANSPORT = "transport_error"
ERROR_PARSE_FAILED = "parse_failed"

_WINDOW_FIELDS = ("granted", "remaining", "resets_at")


def _amount(raw: dict, field: str) -> float:
    value = raw.get(field)
    if value is None or isinstance(value, bool):
        raise ValueError(f"invalid {field}")
    try:
        amount = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"invalid {field}") from None
    if not math.isfinite(amount) or amount < 0:
        raise ValueError(f"invalid {field}")
    return amount


def _reset_at(raw: dict) -> str:
    resets_at = raw.get("resets_at")
    if not isinstance(resets_at, str) or not resets_at.strip():
        raise ValueError("invalid resets_at")
    resets_at = resets_at.strip()
    try:
        datetime.fromisoformat(resets_at.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("invalid resets_at timestamp") from None
    return resets_at


def _quota_window(raw: dict) -> tuple[dict, float, float]:
    if not isinstance(raw, dict):
        raise ValueError("quota is not an object")
    granted = _amount(raw, "granted")
    remaining = _amount(raw, "remaining")
    if granted <= 0:
        raise ValueError("invalid granted amount")
    resets_at = _reset_at(raw)
    used = (granted - remaining) / granted * 100.0
    used = max(0.0, min(100.0, used))
    return {"used_percent": used, "reset_at": resets_at}, granted, remaining


def parse_usage_payload(payload) -> dict:
    """Normalize the Vercel credits payload into windows + plan or raise."""
    if not isinstance(payload, dict):
        raise ValueError("payload is not an object")
    token_pass = payload.get("token_pass")
    if not isinstance(token_pass, dict):
        raise ValueError("missing token_pass object")
    monthly, granted, remaining = _quota_window(token_pass)
    windows = {"monthly": monthly}
    raw_window = payload.get("window")
    if raw_window is not None:
        if not isinstance(raw_window, dict) or not all(
            field in raw_window for field in _WINDOW_FIELDS
        ):
            raise ValueError("invalid window")
        five_hour, _, _ = _quota_window(raw_window)
        windows["five_hour"] = five_hour
    plan = "Token Pass Plus" if granted >= 20 else "Token Pass"
    return {
        "windows": windows,
        "plan": plan,
        "limit_reached": remaining <= 0,
    }


def _available_item(fingerprint: str, parsed: dict, observed_at: str) -> dict:
    return {
        "backend": VERCEL_READER,
        "provider": VERCEL_PROVIDER,
        "account_id": fingerprint,
        "account_name": None,
        "observed_at": observed_at,
        "source": SOURCE,
        "availability": "available",
        "error": None,
        "windows": parsed["windows"],
        "plan": parsed["plan"],
        "limit_reached": parsed["limit_reached"],
    }


def _unavailable_item(fingerprint: str, observed_at: str, error: str) -> dict:
    return {
        "backend": VERCEL_READER,
        "provider": VERCEL_PROVIDER,
        "account_id": fingerprint,
        "account_name": None,
        "observed_at": observed_at,
        "source": SOURCE,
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
    """Distinct Vercel route keys across this user's enabled bots.

    Returns `(fingerprint, api_key)` pairs in first-seen order. The fingerprint
    deduplicates bots sharing one account without exposing the key.
    """
    seen = set()
    keys = []
    for config in bot_service.list_configs(user_id):
        if not getattr(config, "enabled", True):
            continue
        for route in stored_routes_of(config) or []:
            if route.get("provider") != VERCEL_PROVIDER:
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
    """Read one key's credits endpoint and normalize the result."""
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

    Every distinct Vercel key on the enabled bots is probed once. A failed
    key becomes an unavailable `vercel` provider row; the key never appears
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
                    "vercel usage probe failed for account {}: {}",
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
