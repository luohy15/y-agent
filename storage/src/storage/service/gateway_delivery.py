"""Query and coverage-aggregation service for durable gateway_delivery records."""

from __future__ import annotations

import os
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional

from sqlalchemy import func, select

from storage.database.base import get_db
from storage.entity.gateway_delivery import GatewayDeliveryEntity
from storage.util import _time_filter_tz, apply_time_filter, local_today

DEFAULT_STATS_DAYS = 7
MAX_STATS_DAYS = 365
DEFAULT_LOG_LIMIT = 50
MAX_LOG_LIMIT = 200


def _field(row, name, default=None):
    if isinstance(row, Mapping):
        return row.get(name, default)
    return getattr(row, name, default)


def _empty_bucket() -> dict:
    return {
        "total": 0,
        "wechat_total": 0,
        "wechat_sent": 0,
        "wechat_queued": 0,
        "wechat_deferred": 0,
        "wechat_failed": 0,
        "wechat_expired": 0,
        "telegram_total": 0,
        "telegram_sent": 0,
        "telegram_failed": 0,
        "telegram_leak_count": 0,
        "no_channel_failed": 0,
    }


def _finalize_bucket(bucket: dict) -> dict:
    total = bucket["total"]
    rate = round(bucket["wechat_sent"] / total, 4) if total > 0 else 0.0
    return {**bucket, "wechat_coverage_rate": rate}


def _apply_row(bucket: dict, *, channel, preferred_channel, status) -> None:
    bucket["total"] += 1
    if channel == "wechat":
        bucket["wechat_total"] += 1
        if status == "sent":
            bucket["wechat_sent"] += 1
        elif status == "queued":
            bucket["wechat_queued"] += 1
        elif status == "deferred":
            bucket["wechat_deferred"] += 1
        elif status == "expired":
            bucket["wechat_expired"] += 1
        else:
            bucket["wechat_failed"] += 1
    elif channel == "telegram":
        bucket["telegram_total"] += 1
        if status == "sent":
            bucket["telegram_sent"] += 1
        else:
            bucket["telegram_failed"] += 1
        if preferred_channel != "telegram":
            bucket["telegram_leak_count"] += 1
    else:
        bucket["no_channel_failed"] += 1


def _local_day(sent_at_unix: int, local_tz) -> str:
    dt = datetime.fromtimestamp(sent_at_unix / 1000.0, tz=timezone.utc).astimezone(local_tz)
    return dt.date().isoformat()


def summarize_deliveries(rows: Iterable, *, tz: Optional[str] = None) -> dict:
    """Pure aggregation of delivery rows by day, channel, message_type, and failure_reason.

    `wechat_coverage_rate = wechat_sent / total` (0.0 when total == 0).
    `telegram_leak_count` counts deliveries routed to Telegram when the preferred
    channel was not explicitly Telegram.
    """
    local_tz = _time_filter_tz(tz)
    overall = _empty_bucket()
    days: dict[str, dict] = {}
    channels: dict[str, dict] = {
        "wechat": {"total": 0, "sent": 0, "queued": 0, "deferred": 0, "failed": 0, "expired": 0},
        "telegram": {"total": 0, "sent": 0, "failed": 0},
        "none": {"total": 0, "failed": 0},
    }
    by_type: dict[str, dict] = {}
    failure_reasons: dict[str, int] = {}

    for row in rows:
        sent_at_unix = _field(row, "sent_at_unix")
        channel = _field(row, "channel")
        preferred_channel = _field(row, "preferred_channel")
        status = _field(row, "status")
        message_type = _field(row, "message_type") or "general"
        failure_reason = _field(row, "failure_reason")

        _apply_row(overall, channel=channel, preferred_channel=preferred_channel, status=status)

        if isinstance(sent_at_unix, int):
            day = _local_day(sent_at_unix, local_tz)
            day_bucket = days.setdefault(day, _empty_bucket())
            _apply_row(day_bucket, channel=channel, preferred_channel=preferred_channel, status=status)

        if channel == "wechat":
            ch = channels["wechat"]
            ch["total"] += 1
            key = status if status in ("sent", "queued", "deferred", "failed", "expired") else "failed"
            ch[key] += 1
        elif channel == "telegram":
            ch = channels["telegram"]
            ch["total"] += 1
            ch["sent" if status == "sent" else "failed"] += 1
        else:
            ch = channels["none"]
            ch["total"] += 1
            ch["failed"] += 1

        type_bucket = by_type.setdefault(message_type, _empty_bucket())
        _apply_row(type_bucket, channel=channel, preferred_channel=preferred_channel, status=status)

        if failure_reason:
            failure_reasons[failure_reason] = failure_reasons.get(failure_reason, 0) + 1

    by_day = [
        {"date": day, **_finalize_bucket(bucket)}
        for day, bucket in sorted(days.items(), key=lambda pair: pair[0], reverse=True)
    ]
    by_message_type = [
        {"message_type": mtype, **_finalize_bucket(bucket)}
        for mtype, bucket in sorted(by_type.items(), key=lambda pair: (-pair[1]["total"], pair[0]))
    ]
    by_failure_reason = [
        {"failure_reason": reason, "count": count}
        for reason, count in sorted(failure_reasons.items(), key=lambda pair: (-pair[1], pair[0]))
    ]
    return {
        "summary": _finalize_bucket(overall),
        "by_day": by_day,
        "by_channel": channels,
        "by_message_type": by_message_type,
        "by_failure_reason": by_failure_reason,
    }


def get_delivery(user_id: int, delivery_id: str) -> Optional[dict]:
    """One owner-scoped delivery row as a plain dict, or None if absent/foreign."""
    if not isinstance(delivery_id, str) or not delivery_id or not isinstance(user_id, int):
        return None
    with get_db() as db:
        row = db.get(GatewayDeliveryEntity, delivery_id)
        if row is None or row.user_id != user_id:
            return None
        return delivery_to_dict(row)


def delivery_to_dict(row: GatewayDeliveryEntity) -> dict:
    return {
        "delivery_id": row.delivery_id,
        "channel": row.channel,
        "preferred_channel": row.preferred_channel,
        "recipient": row.recipient,
        "message_type": row.message_type,
        "status": row.status,
        "provider_code": row.provider_code,
        "failure_reason": row.failure_reason,
        "retry_count": row.retry_count or 0,
        "chunk_count": row.chunk_count or 0,
        "content_length": row.content_length or 0,
        "content_sha256": row.content_sha256,
        "content_preview": row.content_preview,
        "sent_at_unix": row.sent_at_unix,
        "delivered_at_unix": row.delivered_at_unix,
        "created_at": row.created_at,
    }


def _apply_window(query, *, days: Optional[int], on: Optional[str], from_: Optional[str], to: Optional[str], tz: Optional[str]):
    if on is not None or from_ is not None or to is not None:
        return apply_time_filter(
            query, GatewayDeliveryEntity.sent_at_unix,
            on=on, from_=from_, to=to, field_type="unix_ms", tz=tz,
        )
    if days is not None:
        bounded = max(1, min(MAX_STATS_DAYS, int(days)))
        start_day = (local_today(tz) - timedelta(days=bounded - 1)).isoformat()
        return apply_time_filter(
            query, GatewayDeliveryEntity.sent_at_unix,
            from_=start_day, field_type="unix_ms", tz=tz,
        )
    return query


def get_stats(
    user_id: int,
    *,
    days: int = DEFAULT_STATS_DAYS,
    on: Optional[str] = None,
    from_: Optional[str] = None,
    to: Optional[str] = None,
    tz: Optional[str] = None,
) -> dict:
    bounded_days = max(1, min(MAX_STATS_DAYS, int(days)))
    with get_db() as db:
        stmt = (
            select(
                GatewayDeliveryEntity.sent_at_unix,
                GatewayDeliveryEntity.channel,
                GatewayDeliveryEntity.preferred_channel,
                GatewayDeliveryEntity.message_type,
                GatewayDeliveryEntity.status,
                GatewayDeliveryEntity.failure_reason,
                GatewayDeliveryEntity.provider_code,
                GatewayDeliveryEntity.retry_count,
                GatewayDeliveryEntity.chunk_count,
            )
            .where(GatewayDeliveryEntity.user_id == user_id)
        )
        stmt = _apply_window(stmt, days=bounded_days, on=on, from_=from_, to=to, tz=tz)
        rows = db.execute(stmt).mappings().all()
    payload = summarize_deliveries(rows, tz=tz)
    payload["days"] = bounded_days if (on is None and from_ is None and to is None) else None
    payload["tz"] = tz or os.getenv("Y_AGENT_TIMEZONE") or "local"
    return payload


def list_deliveries(
    user_id: int,
    *,
    limit: int = DEFAULT_LOG_LIMIT,
    offset: int = 0,
    days: Optional[int] = None,
    channel: Optional[str] = None,
    status: Optional[str] = None,
    message_type: Optional[str] = None,
    on: Optional[str] = None,
    from_: Optional[str] = None,
    to: Optional[str] = None,
    tz: Optional[str] = None,
) -> dict:
    bounded_limit = max(1, min(MAX_LOG_LIMIT, int(limit)))
    bounded_offset = max(0, int(offset))
    with get_db() as db:
        base = select(GatewayDeliveryEntity).where(GatewayDeliveryEntity.user_id == user_id)
        if channel == "none":
            base = base.where(GatewayDeliveryEntity.channel.is_(None))
        elif channel:
            base = base.where(GatewayDeliveryEntity.channel == channel)
        if status:
            base = base.where(GatewayDeliveryEntity.status == status)
        if message_type:
            base = base.where(GatewayDeliveryEntity.message_type == message_type)
        base = _apply_window(base, days=days, on=on, from_=from_, to=to, tz=tz)

        count_stmt = select(func.count()).select_from(base.subquery())
        total = int(db.scalar(count_stmt) or 0)
        rows = db.scalars(
            base.order_by(
                GatewayDeliveryEntity.sent_at_unix.desc(),
                GatewayDeliveryEntity.delivery_id.desc(),
            ).limit(bounded_limit).offset(bounded_offset)
        ).all()
        items = [delivery_to_dict(row) for row in rows]
    return {
        "total": total,
        "limit": bounded_limit,
        "offset": bounded_offset,
        "items": items,
    }
