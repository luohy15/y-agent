"""Startup environment check shared by the API and the worker (todo 4639).

Log-only and fail-open. A deploy that loses one of the keys below has failed
silently before: the surface simply returns ``not_configured`` or degrades to a
default with no boot-time evidence. Each resolver names the keys its deployed
process must be given, and a missing key produces one error line instead of
raising, so CloudWatch shows the gap without taking the service down.

No reader is changed here. Callers keep their own defaults and fallbacks.
"""

from __future__ import annotations

import os

from loguru import logger

API_REQUIRED_KEYS = (
    "DATABASE_URL",
    "JWT_SECRET_KEY",
    "TELEGRAM_BOT_TOKEN",
    "Y_AGENT_S3_BUCKET",
    "Y_AGENT_MODULE_MAINTAINER_USER_ID",
    "OPENROUTER_API_KEY",
    "OPENROUTER_MANAGEMENT_KEY",
)

WORKER_REQUIRED_KEYS = (
    "DATABASE_URL",
    "SQS_QUEUE_URL",
    "TELEGRAM_BOT_TOKEN",
    "Y_CODEX_HARNESS",
    "Y_AGENT_MODULE_MAINTAINER_USER_ID",
    "OPENROUTER_MANAGEMENT_KEY",
)


def missing_keys(required: tuple[str, ...]) -> tuple[str, ...]:
    """Return the required keys that are absent or blank."""
    return tuple(key for key in required if not os.environ.get(key, "").strip())


def check_required_keys(required: tuple[str, ...], process: str) -> tuple[str, ...]:
    """Log one ``config_missing`` line per absent key and return them."""
    missing = missing_keys(required)
    for key in missing:
        logger.error("config_missing key={} process={}", key, process)
    return missing
