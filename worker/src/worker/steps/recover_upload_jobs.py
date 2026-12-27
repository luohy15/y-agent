"""Scheduled repair of abandoned upload rows and stale temporary files (todo 5103)."""

from loguru import logger
from storage.service import upload_job as uploads
from storage.util import get_unix_timestamp


def handle_recover_upload_jobs():
    now = get_unix_timestamp()
    expired = 0
    for row in uploads.recovery_candidates(now):
        try:
            if row["status"] == "staged":
                error = uploads.STAGED_EXPIRED
            else:
                error = uploads.DID_NOT_FINISH
            if uploads.recover(row, now, error):
                expired += 1
        except Exception:
            logger.warning("[upload] recovery deferred upload={}", row["upload_id"])
    try:
        cleaned = uploads.cleanup_stale_temp_files(now)
    except Exception:
        logger.warning("[upload] temporary file cleanup failed")
        cleaned = 0
    return {"status": "ok", "expired": expired, "cleaned": cleaned}
