"""Pipeline lock repository — prevents overlapping scheduled runs."""

from datetime import datetime, timezone, timedelta
from typing import Optional

from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError

from storage.entity.pipeline_lock import PipelineLockEntity
from storage.database.base import get_db
from storage.util import format_utc_iso8601, get_utc_iso8601_timestamp


def _parse_iso8601(value: str) -> Optional[datetime]:
    if not value:
        return None
    try:
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def try_acquire_lock(action: str, ttl_seconds: int = 840) -> bool:
    """Try to acquire a lock for a pipeline action.

    Returns True if the lock was acquired (either no existing lock or the
    existing one has expired), False if another invocation is still running.
    Fails open on DB errors so the pipeline is not blocked.
    """
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=ttl_seconds)
    now_iso = get_utc_iso8601_timestamp()
    try:
        with get_db() as session:
            lock = session.query(PipelineLockEntity).filter_by(action=action).first()
            if lock is None:
                session.add(PipelineLockEntity(action=action, locked_at=now_iso))
                return True
            locked_at = _parse_iso8601(lock.locked_at)
            if locked_at is None or locked_at < cutoff:
                lock.locked_at = now_iso
                return True
            return False
    except Exception:
        return True


def release_lock(action: str) -> None:
    """Release a lock by setting locked_at to the epoch."""
    try:
        with get_db() as session:
            lock = session.query(PipelineLockEntity).filter_by(action=action).first()
            if lock:
                lock.locked_at = "2000-01-01T00:00:00.000Z"
    except Exception:
        pass


def _marker_action(action: str, name: str) -> str:
    return f"{action}:{name}"


# Durable marker names written through set_marker(). A marker row is
# "<action>:<name>", and the retention sweep must tell one from a live lock
# row: several live locks also carry colons (email-sync:<user>:<address>,
# refresh_usage_limits:<user>, node-idle-stop:<region>:<instance>), so the
# exclusion matches these suffixes, never every colon. Add a name here when a
# new marker is introduced.
MARKER_NAMES = ("last_success", "stop_requested", "collection_start")
MARKER_SUFFIXES = tuple(f":{name}" for name in MARKER_NAMES)


def set_marker(action: str, name: str, value: datetime, *, overwrite: bool = True) -> None:
    """Persist a timestamp marker, optionally keeping its first value."""
    marker_action = _marker_action(action, name)
    value_iso = value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    with get_db() as session:
        marker = session.query(PipelineLockEntity).filter_by(action=marker_action).first()
        if marker is None:
            session.add(PipelineLockEntity(action=marker_action, locked_at=value_iso))
        elif overwrite:
            marker.locked_at = value_iso


def get_marker(action: str, name: str) -> Optional[datetime]:
    with get_db() as session:
        marker = session.query(PipelineLockEntity).filter_by(
            action=_marker_action(action, name)
        ).first()
        return _parse_iso8601(marker.locked_at) if marker else None


def record_success(action: str) -> None:
    """Persist the completion time of a successful scheduled action."""
    now = _parse_iso8601(get_utc_iso8601_timestamp())
    if now is not None:
        set_marker(action, "last_success", now)


def last_success_at(action: str) -> Optional[datetime]:
    return get_marker(action, "last_success")


def is_locked(action: str, ttl_seconds: int = 840) -> bool:
    """Return True if a live (non-expired) lock exists for this action."""
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=ttl_seconds)
    with get_db() as session:
        lock = session.query(PipelineLockEntity).filter_by(action=action).first()
        if lock is None:
            return False
        locked_at = _parse_iso8601(lock.locked_at)
        if locked_at is None:
            return False
        return locked_at >= cutoff


def any_locked(prefix: str, ttl_seconds: int = 840) -> bool:
    """Return True if any live lock row's action starts with `prefix`.

    Used by the idle-stop sweep with the `node-routine:` prefix (todo 4754): a
    scheduled command in flight must not be hibernated under. A DB error reads
    as busy, so the stop is suppressed rather than taken on an incomplete view.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=ttl_seconds)
    try:
        with get_db() as session:
            rows = session.query(PipelineLockEntity.locked_at).filter(
                PipelineLockEntity.action.startswith(prefix, autoescape=True)
            ).all()
    except Exception:
        return True
    for (locked_at,) in rows:
        parsed = _parse_iso8601(locked_at)
        if parsed is not None and parsed >= cutoff:
            return True
    return False


def try_acquire_exclusive_lock(action: str, ttl_seconds: int) -> bool:
    """Atomically acquire a lock. Concurrent callers cannot both succeed.

    Unlike try_acquire_lock, this does not fail-open: a DB error propagates.
    Insert uses a uniqueness conflict, and a live lock is taken only by a
    compare-and-set update on an expired timestamp.
    """
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=ttl_seconds)
    now_iso = get_utc_iso8601_timestamp()
    cutoff_iso = format_utc_iso8601(cutoff)
    with get_db() as session:
        table = PipelineLockEntity.__table__
        dialect = session.get_bind().dialect.name
        if dialect == "postgresql":
            statement = (
                pg_insert(table)
                .values(action=action, locked_at=now_iso)
                .on_conflict_do_update(
                    index_elements=("action",),
                    set_={"locked_at": now_iso},
                    where=table.c.locked_at < cutoff_iso,
                )
                .returning(table.c.action)
            )
            return session.execute(statement).scalar_one_or_none() is not None
        try:
            with session.begin_nested():
                session.add(PipelineLockEntity(action=action, locked_at=now_iso))
                session.flush()
            return True
        except IntegrityError:
            result = session.execute(
                update(table)
                .where(table.c.action == action)
                .where(table.c.locked_at < cutoff_iso)
                .values(locked_at=now_iso)
            )
            return result.rowcount == 1
