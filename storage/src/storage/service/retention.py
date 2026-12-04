"""Bounded retention for host-owned operational tables (todo 4571).

This module rolls off only B-class surfaces: per-request detail, delivery
receipts, and transient state whose long-term value is already folded into a
durable rollup (`model_usage_window` day grain, `chat_model_activity`,
`api_latency_rollup`, the todo/note/decision record, ...). A-class stores and
module-owned tables are never touched here, and the frozen pre-4570 usage
copies are not a target. The retention contract lives in
`pages/feature-y-agent-data-retention.md`.

`run()` is the whole job. It is safe to repeat: each table is swept in bounded
batches under one cutoff snapshot, so an interrupted or skipped run simply
leaves the remaining rows for the next one.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

from storage.repository import retention as repo
from storage.util import format_utc_iso8601, local_today


MAINTENANCE_ACTION = "retention_maintenance"
BATCH_SIZE = 2000
MAX_BATCHES = 100

CHAT_REQUEST_USAGE = timedelta(days=90)
MODEL_REQUEST_USAGE = timedelta(days=180)
MODEL_USAGE_HOURS = timedelta(days=90)
SUBSCRIPTION_LIMIT_ATTEMPTS = timedelta(days=90)
SUBSCRIPTION_LIMIT_OBSERVATIONS = timedelta(days=366)
CHAT_MODEL_ACTIVITY = timedelta(days=366)
CHAT_WAKEUPS = timedelta(days=30)
WECHAT_LOG = timedelta(days=90)
DEV_RELEASE_WAITERS = timedelta(days=30)
UPLOAD_JOBS = timedelta(days=30)
# Every lock TTL is at most one hour (`try_acquire_lock` defaults to 840s and
# the retention step uses 3600s), so a row this old is certainly expired. The
# contract's "TTL + 1d" and this one-day window differ by at most an hour and
# no live lock can fall inside that difference.
PIPELINE_LOCKS = timedelta(days=1)


def _cutoff_ms(now: datetime, delta: timedelta) -> int:
    return int((now - delta).timestamp() * 1000)


def _cutoff_label(value: Any) -> str:
    """A JSON-safe label for a typed cutoff."""
    if isinstance(value, datetime):
        return format_utc_iso8601(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, int):
        return format_utc_iso8601(datetime.fromtimestamp(value / 1000, timezone.utc))
    return str(value)


def _specs(now: datetime) -> list[tuple[str, Any, Callable[..., int]]]:
    """The retention policy: (surface, typed cutoff, sweep function)."""
    return [
        (
            "chat_request_usage",
            format_utc_iso8601(now - CHAT_REQUEST_USAGE),
            repo.sweep_chat_request_usage,
        ),
        (
            "model_request_usage",
            now - MODEL_REQUEST_USAGE,
            repo.sweep_model_request_usage,
        ),
        (
            "model_usage_window_hour",
            now - MODEL_USAGE_HOURS,
            repo.sweep_model_usage_hours,
        ),
        (
            "subscription_limit_attempt",
            now - SUBSCRIPTION_LIMIT_ATTEMPTS,
            repo.sweep_subscription_limit_attempts,
        ),
        (
            "subscription_limit_observation",
            now - SUBSCRIPTION_LIMIT_OBSERVATIONS,
            repo.sweep_subscription_limit_observations,
        ),
        (
            "chat_model_activity",
            local_today() - CHAT_MODEL_ACTIVITY,
            repo.sweep_chat_model_activity,
        ),
        (
            "chat_wakeup",
            _cutoff_ms(now, CHAT_WAKEUPS),
            repo.sweep_chat_wakeups,
        ),
        (
            "wechat_outbox",
            _cutoff_ms(now, WECHAT_LOG),
            repo.sweep_wechat_outbox,
        ),
        (
            "wechat_inbound",
            _cutoff_ms(now, WECHAT_LOG),
            repo.sweep_wechat_inbound,
        ),
        (
            "dev_release_waiter",
            _cutoff_ms(now, DEV_RELEASE_WAITERS),
            repo.sweep_dev_release_waiters,
        ),
        (
            "upload_job",
            _cutoff_ms(now, UPLOAD_JOBS),
            repo.sweep_upload_jobs,
        ),
        (
            "pipeline_lock",
            format_utc_iso8601(now - PIPELINE_LOCKS),
            repo.sweep_pipeline_locks,
        ),
    ]


def _run_one(
    sweep: Callable[..., int],
    cutoff: Any,
    *,
    dry_run: bool,
    batch_size: int,
    max_batches: int,
) -> dict:
    if dry_run:
        return {"matched": sweep(cutoff, batch_size=batch_size, dry_run=True)}
    deleted = 0
    batches = 0
    truncated = False
    while batches < max_batches:
        count = sweep(cutoff, batch_size=batch_size, dry_run=False)
        deleted += count
        batches += 1
        if count < batch_size:
            break
        if batches >= max_batches:
            truncated = True
    return {"deleted": deleted, "batches": batches, "truncated": truncated}


def run(
    *,
    dry_run: bool = False,
    now: datetime | None = None,
    batch_size: int = BATCH_SIZE,
    max_batches: int = MAX_BATCHES,
) -> dict:
    """Sweep every B-class surface once.

    `dry_run` reports the matching row count per surface without deleting.
    A real run deletes at most `batch_size * max_batches` rows per surface and
    reports `truncated` when that cap was reached, leaving the rest for the
    next run.
    """
    if batch_size <= 0 or max_batches < 0:
        raise ValueError("invalid retention batch bounds")
    now = now or datetime.now(timezone.utc)
    specs = _specs(now)
    tables = {
        name: _run_one(
            sweep,
            cutoff,
            dry_run=dry_run,
            batch_size=batch_size,
            max_batches=max_batches,
        )
        for name, cutoff, sweep in specs
    }
    return {
        "dry_run": dry_run,
        "cutoffs": {name: _cutoff_label(cutoff) for name, cutoff, _ in specs},
        "tables": tables,
    }
