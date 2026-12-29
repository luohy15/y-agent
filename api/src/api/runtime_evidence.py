"""Read-through runtime probe for todo reads (todo 5166).

The scheduled worker refresh runs every five minutes, too slow to show a
short-lived tmux job. Todo reads probe the owner's default VM synchronously
when they include an active todo and store the snapshot with the same
monotonic upsert as the worker writers.
"""

import asyncio

from loguru import logger

from agent.trace_runtime_probe import probe_owner
from storage.repository.trace_runtime import upsert_snapshot
from storage.util import get_unix_timestamp


def refresh_runtime_evidence(user_id: int) -> None:
    """Probe the owner once and store the result; failures keep the read working."""
    try:
        observed_at = get_unix_timestamp()
        jobs = asyncio.run(probe_owner(user_id))
        upsert_snapshot(user_id, observed_at, ok=jobs is not None, jobs=jobs or {})
    except Exception:
        logger.exception("runtime_evidence: read-through probe failed: user_id={}", user_id)
