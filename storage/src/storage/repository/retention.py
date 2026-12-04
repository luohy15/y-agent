"""Batched retention sweeps for host-owned transient tables (todo 4571).

Each sweep applies the cutoff predicate owned by `storage.service.retention`,
removes at most `batch_size` rows, and returns the number removed (or the
number matched, when `dry_run`). Keeping the SQL here leaves the service with
the policy alone: which table rolls off and after how long.

Only terminal rows and rows already superseded by a durable rollup are swept.
A-class stores, module-owned tables and the frozen pre-4570 usage copies are
never referenced from this module.
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import and_, delete, func, or_, select, tuple_

from storage.database.base import get_db
from storage.entity.chat_model_activity import ChatModelActivityEntity
from storage.entity.chat_request_usage import ChatRequestUsageEntity
from storage.entity.chat_wakeup import ChatWakeupEntity
from storage.entity.dev_release_waiter import DevReleaseWaiterEntity
from storage.entity.model_request_usage import ModelRequestUsageEntity
from storage.entity.model_usage_window import ModelUsageWindowEntity
from storage.entity.pipeline_lock import PipelineLockEntity
from storage.entity.subscription_limit_attempt import SubscriptionLimitAttemptEntity
from storage.entity.subscription_limit_observation import SubscriptionLimitObservationEntity
from storage.entity.upload_job import UploadJobEntity
from storage.entity.wechat import WechatInboundEntity, WechatOutboxEntity
from storage.repository.pipeline_lock import MARKER_SUFFIXES


def _terminal_before(entity, statuses: tuple[str, ...], cutoff_ms: int):
    """A terminal row whose final transition happened before the cutoff.

    `updated_at_unix` is the terminal transition time. A legacy row that never
    received one falls back to its insertion time, so it cannot live forever.
    """
    return and_(
        entity.status.in_(statuses),
        or_(
            entity.updated_at_unix < cutoff_ms,
            and_(entity.updated_at_unix.is_(None), entity.created_at_unix < cutoff_ms),
        ),
    )


def _sweep(entity, predicate, *, batch_size: int, dry_run: bool, key_column=None) -> int:
    """Delete one bounded batch by primary key; count only when dry-run."""
    key = entity.id if key_column is None else key_column
    with get_db() as session:
        if dry_run:
            return int(
                session.scalar(
                    select(func.count()).select_from(entity).where(predicate)
                )
                or 0
            )
        keys = session.scalars(
            select(key).where(predicate).order_by(key).limit(batch_size)
        ).all()
        if not keys:
            return 0
        result = session.execute(
            delete(entity)
            .where(key.in_(keys))
            .execution_options(synchronize_session=False)
        )
        return int(result.rowcount or 0)


def sweep_chat_request_usage(cutoff: str, *, batch_size: int, dry_run: bool) -> int:
    """Per-request transcript rows; `requested_at` is a sortable ISO string."""
    return _sweep(
        ChatRequestUsageEntity,
        ChatRequestUsageEntity.requested_at < cutoff,
        batch_size=batch_size,
        dry_run=dry_run,
    )


def sweep_model_request_usage(cutoff: datetime, *, batch_size: int, dry_run: bool) -> int:
    """Per-request ledger rows; day-grain `model_usage_window` keeps the series."""
    return _sweep(
        ModelRequestUsageEntity,
        ModelRequestUsageEntity.occurred_at < cutoff,
        batch_size=batch_size,
        dry_run=dry_run,
    )


def sweep_model_usage_hours(cutoff: datetime, *, batch_size: int, dry_run: bool) -> int:
    """Hour-grain rollup rows only; day grain is A-class and stays forever."""
    return _sweep(
        ModelUsageWindowEntity,
        and_(
            ModelUsageWindowEntity.grain == "hour",
            ModelUsageWindowEntity.window_start < cutoff,
        ),
        batch_size=batch_size,
        dry_run=dry_run,
    )


def sweep_subscription_limit_attempts(cutoff: datetime, *, batch_size: int, dry_run: bool) -> int:
    """Attempt rows; their observations cascade with them at the database."""
    return _sweep(
        SubscriptionLimitAttemptEntity,
        SubscriptionLimitAttemptEntity.attempted_at < cutoff,
        batch_size=batch_size,
        dry_run=dry_run,
    )


def sweep_subscription_limit_observations(cutoff: datetime, *, batch_size: int, dry_run: bool) -> int:
    """Observation rows whose attempt row has already left the window."""
    return _sweep(
        SubscriptionLimitObservationEntity,
        SubscriptionLimitObservationEntity.created_at < cutoff,
        batch_size=batch_size,
        dry_run=dry_run,
    )


def sweep_chat_model_activity(cutoff: date, *, batch_size: int, dry_run: bool) -> int:
    """Derived per-chat activity, rebuildable from `chat`."""
    return _sweep(
        ChatModelActivityEntity,
        ChatModelActivityEntity.usage_date < cutoff,
        batch_size=batch_size,
        dry_run=dry_run,
    )


def sweep_chat_wakeups(cutoff_ms: int, *, batch_size: int, dry_run: bool) -> int:
    """Terminal delivery receipts only; a pending wakeup is live work."""
    return _sweep(
        ChatWakeupEntity,
        _terminal_before(
            ChatWakeupEntity, ("delivered", "cancelled", "failed"), cutoff_ms
        ),
        batch_size=batch_size,
        dry_run=dry_run,
    )


def sweep_wechat_outbox(cutoff_ms: int, *, batch_size: int, dry_run: bool) -> int:
    """Terminal outbound delivery rows; pending/blocked rows are live queue."""
    return _sweep(
        WechatOutboxEntity,
        _terminal_before(WechatOutboxEntity, ("sent", "failed"), cutoff_ms),
        batch_size=batch_size,
        dry_run=dry_run,
        key_column=WechatOutboxEntity.seq,
    )


def sweep_wechat_inbound(cutoff_ms: int, *, batch_size: int, dry_run: bool) -> int:
    """Inbound receipts; the table has a composite key instead of an id."""
    predicate = WechatInboundEntity.created_at_unix < cutoff_ms
    with get_db() as session:
        if dry_run:
            return int(
                session.scalar(
                    select(func.count()).select_from(WechatInboundEntity).where(predicate)
                )
                or 0
            )
        keys = session.execute(
            select(WechatInboundEntity.account, WechatInboundEntity.message_id)
            .where(predicate)
            .limit(batch_size)
        ).all()
        if not keys:
            return 0
        pairs = tuple_(
            WechatInboundEntity.account, WechatInboundEntity.message_id
        ).in_([tuple(row) for row in keys])
        result = session.execute(
            delete(WechatInboundEntity)
            .where(pairs)
            .execution_options(synchronize_session=False)
        )
        return int(result.rowcount or 0)


def sweep_dev_release_waiters(cutoff_ms: int, *, batch_size: int, dry_run: bool) -> int:
    """Terminal queue receipts; pending waiters are the live FIFO."""
    return _sweep(
        DevReleaseWaiterEntity,
        _terminal_before(
            DevReleaseWaiterEntity, ("granted", "cancelled", "rejected"), cutoff_ms
        ),
        batch_size=batch_size,
        dry_run=dry_run,
    )


def sweep_upload_jobs(cutoff_ms: int, *, batch_size: int, dry_run: bool) -> int:
    """Terminal ingest queue rows; authorized/staged/transferring may still run."""
    return _sweep(
        UploadJobEntity,
        _terminal_before(UploadJobEntity, ("saved", "failed"), cutoff_ms),
        batch_size=batch_size,
        dry_run=dry_run,
    )


def sweep_pipeline_locks(cutoff: str, *, batch_size: int, dry_run: bool) -> int:
    """Expired lock rows only, never a durable marker row.

    A marker is `<action>:<name>`; a live functional lock also carries colons
    (`email-sync:<user>:<address>`, `refresh_usage_limits:<user>`,
    `node-idle-stop:<region>:<instance>`), so the exclusion matches the known
    marker suffixes from `storage.repository.pipeline_lock` rather than every
    colon. Expired functional locks stay in scope for reaping.
    """
    return _sweep(
        PipelineLockEntity,
        and_(
            PipelineLockEntity.locked_at < cutoff,
            *(
                ~PipelineLockEntity.action.like(f"%{suffix}")
                for suffix in MARKER_SUFFIXES
            ),
        ),
        batch_size=batch_size,
        dry_run=dry_run,
        key_column=PipelineLockEntity.action,
    )
