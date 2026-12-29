"""Runtime-evidence refresh for the watchdog pass (todo 4070, todo 4077).

One probe per owner, written to `trace_runtime_snapshot`, so both the todo list
and the under-lock fault recheck derive from the same evidence. Writers own
that table: this module's scheduled `refresh_trace_runtime`, the session-end
reconcile's one owner probe (`worker.session_end`), and the API read-through
probe for todo reads (`api.runtime_evidence`, todo 5166).
"""

from typing import Optional, Set

from loguru import logger

from agent.trace_runtime_probe import (PROBE_SCRIPT as PROBE_SCRIPT,
                                       parse_probe as parse_probe,
                                       probe_owner as probe_owner)
from storage.database.base import get_db
from storage.entity.todo import TodoEntity
from storage.repository.trace_runtime import upsert_snapshot
from storage.util import get_unix_timestamp


def _candidate_owners() -> Set[int]:
    """Every owner with an active todo.

    A running chat no longer subsumes a live tmux job, so those owners still
    need a fresh probe.
    """
    with get_db() as session:
        rows = (session.query(TodoEntity.user_id)
                .filter(TodoEntity.status == "active").distinct().all())
    return {row[0] for row in rows}


async def refresh_trace_runtime(now_ms: Optional[int] = None) -> dict:
    """Probe each candidate owner once and store the result.

    A failed write is logged and counted; it never aborts the other owners.
    """
    now_ms = now_ms if now_ms is not None else get_unix_timestamp()
    owners = _candidate_owners()
    counts = {"owners": len(owners), "written": 0, "unknown": 0, "failed": 0}
    for user_id in sorted(owners):
        jobs = await probe_owner(user_id)
        try:
            upsert_snapshot(user_id, now_ms, ok=jobs is not None, jobs=jobs or {})
            counts["written"] += 1
            if jobs is None:
                counts["unknown"] += 1
        except Exception:
            logger.exception("trace_runtime: snapshot write failed: user_id={}", user_id)
            counts["failed"] += 1
    return {"status": "ok", "action": "trace_runtime", **counts}
