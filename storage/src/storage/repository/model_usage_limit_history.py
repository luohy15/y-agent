"""Function-based repository for subscription limit-window history (todo 3717).

Per todo 4570 the tables are provider-neutral: `subscription_limit_attempt`
owns success/failure (`error IS NULL` means success) and one account-level
observation per (attempt, provider, reader, account_key) plus one window
observation per reported window. A retried write of the same attempt_id is a
no-op (`ON CONFLICT DO NOTHING` on both tables). Range reads are bounded by
`attempted_at`, converted to UTC by the caller, and have no LIMIT: the service
refuses an oversized range before it asks, rather than silently truncating.
"""

from datetime import datetime

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy import select

from storage.database.base import get_db
from storage.entity.subscription_limit_attempt import SubscriptionLimitAttemptEntity
from storage.entity.subscription_limit_observation import SubscriptionLimitObservationEntity


def _attempt_values(row: dict) -> dict:
    return dict(
        attempt_id=row["attempt_id"],
        user_id=row["user_id"],
        attempted_at=row["attempted_at"],
        trigger=row["trigger"],
        error=row.get("error"),
    )


def _observation_values(row: dict) -> dict:
    return dict(
        attempt_id=row["attempt_id"],
        user_id=row["user_id"],
        provider=row.get("provider") or "",
        reader=row.get("reader") or "",
        account_key=row.get("account_key") or "",
        account_name=row.get("account_name"),
        state=row["state"],
        error=row.get("error"),
        observed_at=row.get("observed_at"),
        window_kind=row.get("window_kind"),
        window_minutes=row.get("window_minutes"),
        used_percent=row.get("used_percent"),
        reset_at=row.get("reset_at"),
        plan=row.get("plan"),
        limit_reached=row.get("limit_reached"),
    )


def insert_attempt(attempt: dict, observations: list[dict]) -> bool:
    """Insert one attempt and its observations in a single transaction.

    Returns True when this call wrote the attempt, False when attempt_id was
    already stored (the observations are then skipped too).
    """
    with get_db() as session:
        stmt = (
            insert(SubscriptionLimitAttemptEntity)
            .values(**_attempt_values(attempt))
            .on_conflict_do_nothing(index_elements=["attempt_id"])
            .returning(SubscriptionLimitAttemptEntity.attempt_id)
        )
        # RETURNING is empty exactly on conflict; rowcount is -1 for
        # INSERT ... ON CONFLICT DO NOTHING under psycopg.
        inserted = session.execute(stmt).scalar_one_or_none()
        if inserted is None:
            return False
        if observations:
            obs_stmt = (
                insert(SubscriptionLimitObservationEntity)
                .values([_observation_values(row) for row in observations])
                .on_conflict_do_nothing(
                    index_elements=["attempt_id", "provider", "reader", "account_key", "window_kind"],
                )
            )
            session.execute(obs_stmt)
        session.flush()
        return True


def _attempt_ids(user_id: int, start: datetime, end: datetime):
    return select(SubscriptionLimitAttemptEntity.attempt_id).where(
        SubscriptionLimitAttemptEntity.user_id == user_id,
        SubscriptionLimitAttemptEntity.attempted_at >= start,
        SubscriptionLimitAttemptEntity.attempted_at < end,
    )


def count_observations(user_id: int, start: datetime, end: datetime) -> int:
    with get_db() as session:
        return int(
            session.query(SubscriptionLimitObservationEntity)
            .filter(
                SubscriptionLimitObservationEntity.user_id == user_id,
                SubscriptionLimitObservationEntity.attempt_id.in_(
                    _attempt_ids(user_id, start, end)
                ),
            )
            .count()
        )


def count_attempts(user_id: int, start: datetime, end: datetime) -> int:
    with get_db() as session:
        return int(
            session.query(SubscriptionLimitAttemptEntity)
            .filter(
                SubscriptionLimitAttemptEntity.user_id == user_id,
                SubscriptionLimitAttemptEntity.attempted_at >= start,
                SubscriptionLimitAttemptEntity.attempted_at < end,
            )
            .count()
        )


def list_attempts(user_id: int, start: datetime, end: datetime) -> list[SubscriptionLimitAttemptEntity]:
    with get_db() as session:
        rows = (
            session.query(SubscriptionLimitAttemptEntity)
            .filter(
                SubscriptionLimitAttemptEntity.user_id == user_id,
                SubscriptionLimitAttemptEntity.attempted_at >= start,
                SubscriptionLimitAttemptEntity.attempted_at < end,
            )
            .order_by(
                SubscriptionLimitAttemptEntity.attempted_at.asc(),
                SubscriptionLimitAttemptEntity.attempt_id.asc(),
            )
            .all()
        )
        session.expunge_all()
        return rows


def list_observations(user_id: int, start: datetime, end: datetime) -> list[SubscriptionLimitObservationEntity]:
    with get_db() as session:
        rows = (
            session.query(SubscriptionLimitObservationEntity)
            .filter(
                SubscriptionLimitObservationEntity.user_id == user_id,
                SubscriptionLimitObservationEntity.attempt_id.in_(
                    _attempt_ids(user_id, start, end)
                ),
            )
            .order_by(
                SubscriptionLimitObservationEntity.attempt_id.asc(),
                SubscriptionLimitObservationEntity.reader.asc(),
                SubscriptionLimitObservationEntity.window_kind.asc(),
            )
            .all()
        )
        session.expunge_all()
        return rows
