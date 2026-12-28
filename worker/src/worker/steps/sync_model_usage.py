"""Scheduled action: roll each user's request ledger into model_usage_window.

Runs every 5 minutes on an EventBridge schedule (todo 4465; hourly at minute 50
before that). Every provider, including `openrouter`, is a per-user ledger
rollup (todo 5126), so it iterates users and never writes an account-wide
analytics aggregate. Since todo 5146 this scheduled worker is the only
automatic writer of `model_usage_window`; the HTTP API and web panel never
trigger a sync.

Both grains live in one table: `grain='day' | 'hour'`, keyed on
(user, grain, window_start, provider, model, backend). The rollup covers
[yesterday, today] so the previous day's final hour is repaired after
midnight (todo 3165). `chat_model_activity` is written with closeout,
transcript upload and inline completion instead of this schedule.
"""

from loguru import logger

from storage.service import model_pricing as pricing_service
from storage.service import model_usage_window as usage_service
from storage.service import pipeline_lock as pipeline_lock_service
from storage.service.user import list_users


LOCK_NAME = "sync_model_usage"


async def handle_sync_model_usage() -> dict:
    if not pipeline_lock_service.try_acquire_lock(LOCK_NAME):
        logger.info("sync_model_usage: lock held, skipping")
        return {"status": "skip", "action": LOCK_NAME, "reason": "lock held"}

    try:
        results = []
        for user in list_users():
            overrides = pricing_service.load_overrides(user.id)
            provider_aliases = overrides["aliases"]
            flat_subscriptions = overrides["flat_subscriptions"]
            envelope = usage_service.sync(
                user.id, provider_aliases=provider_aliases,
                flat_subscriptions=flat_subscriptions)
            results.append(envelope)

        total_rows = 0
        for envelope in results:
            for r in envelope.get("results") or []:
                total_rows += r.get("rows", 0)
        logger.info("sync_model_usage: {} pulls, {} rows total", len(results), total_rows)
        return {
            "status": "ok",
            "action": LOCK_NAME,
            "rows": total_rows,
            "results": results,
        }
    finally:
        pipeline_lock_service.release_lock(LOCK_NAME)
