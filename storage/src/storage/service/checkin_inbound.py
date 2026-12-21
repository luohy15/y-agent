"""Shared `/checkin` inbound command dispatch for gateway channels.

Telegram webhook and WeChat bridge inbound recognize the deterministic
`/checkin ...` prefix, bind the authenticated owner, and call the published
checkin module's `POST /inbound` route in-process. No chat, route, quote, or
LLM turn is involved; the caller delivers the returned receipt on the same
channel. The checkin module owns command parsing and semantics.
"""

from __future__ import annotations

import asyncio
from typing import Optional

from loguru import logger

CHECKIN_COMMAND = "/checkin"
CHECKIN_MODULE_SLUG = "checkin"
UNAVAILABLE_REPLY = "Check-in command is unavailable right now."


def is_checkin_command(text) -> bool:
    """True for `/checkin` or `/checkin ...` (leading whitespace ignored)."""
    if not isinstance(text, str):
        return False
    stripped = text.lstrip()
    return (
        stripped == CHECKIN_COMMAND
        or stripped.startswith(CHECKIN_COMMAND + " ")
        or stripped.startswith(CHECKIN_COMMAND + "\n")
    )


def _reply_text(result) -> Optional[str]:
    """Extract the receipt text from the module's `/inbound` response."""
    if not isinstance(result, dict):
        return None
    candidates = [result]
    data = result.get("data")
    if isinstance(data, dict):
        candidates.append(data)
    for body in candidates:
        for key in ("reply", "message", "text"):
            value = body.get(key)
            if isinstance(value, str) and value.strip():
                return value
    return None


def _call_inbound(user_id: int, text: str):
    from agent.module_host import published_module_json, request_owner

    with request_owner(user_id):
        return published_module_json(
            user_id,
            CHECKIN_MODULE_SLUG,
            "POST",
            "/inbound",
            body={"text": text.strip()},
            timeout=5.0,
        )


async def handle_checkin_inbound(user_id: int, text: str) -> str:
    """Dispatch one `/checkin ...` command to the module; never raises.

    Returns the module's receipt text, or a short unavailable notice when the
    module is inactive, the caller is not the configured maintainer, or the
    call fails. All failures are logged without the command text.
    """
    try:
        result = await asyncio.to_thread(_call_inbound, user_id, text)
    except Exception as exc:
        logger.warning("checkin inbound failed user_id={} err={}", user_id, type(exc).__name__)
        return UNAVAILABLE_REPLY
    reply = _reply_text(result)
    if reply is None:
        logger.warning("checkin inbound returned no reply user_id={}", user_id)
        return UNAVAILABLE_REPLY
    return reply
