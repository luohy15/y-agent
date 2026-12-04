"""Scheduled bounded retention maintenance for host-owned transient tables."""

from loguru import logger

from storage.service import pipeline_lock as pipeline_lock_service
from storage.service import retention as retention_service


LOCK_NAME = retention_service.MAINTENANCE_ACTION
LOCK_TTL_SECONDS = 3600


async def handle_retention_maintenance(dry_run: bool = False) -> dict:
    """Run one retention pass; a held lock skips this tick.

    The daily schedule passes no `dry_run`; a manual invoke may set it to
    report matching row counts without deleting.
    """
    if not pipeline_lock_service.try_acquire_exclusive_lock(LOCK_NAME, LOCK_TTL_SECONDS):
        logger.info("retention_maintenance: lock held, skipping")
        return {"status": "skip", "action": LOCK_NAME, "reason": "lock held"}

    try:
        result = retention_service.run(dry_run=dry_run)
        if not dry_run:
            pipeline_lock_service.record_success(LOCK_NAME)
        logger.info(
            "retention_maintenance: dry_run={} tables={}",
            dry_run,
            result["tables"],
        )
        return {"status": "ok", "action": LOCK_NAME, **result}
    finally:
        pipeline_lock_service.release_lock(LOCK_NAME)
