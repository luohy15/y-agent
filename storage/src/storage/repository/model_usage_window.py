"""Function-based model_usage_window repository (idempotent window upsert)."""

from datetime import datetime

from sqlalchemy import Date, Float
from sqlalchemy import and_ as sa_and
from sqlalchemy import case as sa_case
from sqlalchemy import cast as sa_cast
from sqlalchemy import delete as sa_delete
from sqlalchemy import func as sa_func
from sqlalchemy import null as sa_null
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from storage.database.base import get_db
from storage.entity.model_usage_window import ModelUsageWindowEntity

_COUNTERS = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "requests",
)

# Columns the Bot Usage payload needs. Selecting only these skips ORM entity
# hydration on the page's large reads (todo 4674).
_PAYLOAD_COLUMNS = (
    ModelUsageWindowEntity.window_start,
    ModelUsageWindowEntity.grain,
    ModelUsageWindowEntity.provider,
    ModelUsageWindowEntity.backend,
    ModelUsageWindowEntity.basis,
    ModelUsageWindowEntity.model,
    ModelUsageWindowEntity.input_tokens,
    ModelUsageWindowEntity.output_tokens,
    ModelUsageWindowEntity.cache_write_tokens,
    ModelUsageWindowEntity.cache_read_tokens,
    ModelUsageWindowEntity.requests,
    ModelUsageWindowEntity.duration_ms,
    ModelUsageWindowEntity.throughput_tps,
    ModelUsageWindowEntity.cost,
    ModelUsageWindowEntity.cost_basis,
    ModelUsageWindowEntity.updated_at,
)

_UPDATE_FIELDS = (
    "basis",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "requests",
    "duration_ms",
    "throughput_tps",
    "cost",
    "cost_basis",
    "updated_at",
)

# Multi-row upsert batch size; each row binds 16 columns.
_UPSERT_BATCH_SIZE = 500


def _values(user_id: str, row: dict, updated_at: datetime) -> dict:
    return dict(
        user_id=user_id,
        grain=row["grain"],
        window_start=row["window_start"],
        provider=row["provider"],
        backend=row.get("backend") or "",
        basis=row.get("basis") or "ledger_rollup",
        model=row.get("model") or "*",
        input_tokens=int(row.get("input_tokens") or 0),
        output_tokens=int(row.get("output_tokens") or 0),
        cache_read_tokens=int(row.get("cache_read_tokens") or 0),
        cache_write_tokens=int(row.get("cache_write_tokens") or 0),
        requests=int(row.get("requests") or 0),
        duration_ms=row.get("duration_ms"),
        throughput_tps=row.get("throughput_tps"),
        cost=float(row.get("cost") or 0.0),
        cost_basis=row.get("cost_basis") or "unknown",
        updated_at=updated_at,
    )


def _upsert_rows_in_session(session, user_id: str, rows: list[dict],
                            updated_at: datetime) -> int:
    dialect = session.get_bind().dialect.name
    insert = pg_insert if dialect == "postgresql" else sqlite_insert
    for offset in range(0, len(rows), _UPSERT_BATCH_SIZE):
        batch = rows[offset:offset + _UPSERT_BATCH_SIZE]
        stmt = insert(ModelUsageWindowEntity).values([
            _values(user_id, row, updated_at) for row in batch
        ])
        stmt = stmt.on_conflict_do_update(
            index_elements=["user_id", "grain", "window_start", "provider", "model", "backend"],
            set_={name: getattr(stmt.excluded, name) for name in _UPDATE_FIELDS},
        )
        session.execute(stmt)
    session.flush()
    return len(rows)


def upsert_rows(user_id: str, rows: list[dict], updated_at: datetime) -> int:
    if not rows:
        return 0
    with get_db() as session:
        return _upsert_rows_in_session(session, user_id, rows, updated_at)


def delete_window(user_id: str, provider: str, start: datetime, end: datetime,
                  grain: str | None = None) -> int:
    """Delete one provider's rows in [start, end), optionally one grain."""
    with get_db() as session:
        query = sa_delete(ModelUsageWindowEntity).where(
            ModelUsageWindowEntity.user_id == user_id,
            ModelUsageWindowEntity.provider == provider,
            ModelUsageWindowEntity.window_start >= start,
            ModelUsageWindowEntity.window_start < end,
        )
        if grain:
            query = query.where(ModelUsageWindowEntity.grain == grain)
        return int(session.execute(query).rowcount or 0)


def replace_window(user_id: str, provider: str, start: datetime, end: datetime,
                   rows: list[dict], updated_at: datetime,
                   grain: str | None = None) -> int:
    """Delete one provider window and upsert its replacement rows atomically."""
    with get_db() as session:
        query = sa_delete(ModelUsageWindowEntity).where(
            ModelUsageWindowEntity.user_id == user_id,
            ModelUsageWindowEntity.provider == provider,
            ModelUsageWindowEntity.window_start >= start,
            ModelUsageWindowEntity.window_start < end,
        )
        if grain:
            query = query.where(ModelUsageWindowEntity.grain == grain)
        session.execute(query)
        if rows:
            _upsert_rows_in_session(session, user_id, rows, updated_at)
        return len(rows)


def list_between(user_id: str, start: datetime, end: datetime, provider: str | None = None,
                 grain: str | None = None, limit: int = 100000) -> list[ModelUsageWindowEntity]:
    with get_db() as session:
        query = select(ModelUsageWindowEntity).where(
            ModelUsageWindowEntity.user_id == user_id,
            ModelUsageWindowEntity.window_start >= start,
            ModelUsageWindowEntity.window_start < end,
        )
        if provider:
            query = query.where(ModelUsageWindowEntity.provider == provider)
        if grain:
            query = query.where(ModelUsageWindowEntity.grain == grain)
        query = query.order_by(
            ModelUsageWindowEntity.window_start.desc(),
            ModelUsageWindowEntity.provider.asc(),
            ModelUsageWindowEntity.model.asc(),
            ModelUsageWindowEntity.backend.asc(),
        ).limit(limit)
        rows = session.execute(query).scalars().all()
        session.expunge_all()
        return list(rows)


def list_columns_between(user_id: str, start: datetime, end: datetime,
                         provider: str | None = None, grain: str | None = None,
                         limit: int | None = 100000):
    """Same window and order as `list_between`, but payload columns only.

    Returns plain rows instead of ORM entities, so a large read never pays for
    entity hydration (todo 4674). `limit=None` reads the whole window.
    """
    with get_db() as session:
        query = select(*_PAYLOAD_COLUMNS).where(
            ModelUsageWindowEntity.user_id == user_id,
            ModelUsageWindowEntity.window_start >= start,
            ModelUsageWindowEntity.window_start < end,
        )
        if provider:
            query = query.where(ModelUsageWindowEntity.provider == provider)
        if grain:
            query = query.where(ModelUsageWindowEntity.grain == grain)
        query = query.order_by(
            ModelUsageWindowEntity.window_start.desc(),
            ModelUsageWindowEntity.provider.asc(),
            ModelUsageWindowEntity.model.asc(),
            ModelUsageWindowEntity.backend.asc(),
        )
        if limit is not None:
            query = query.limit(limit)
        return list(session.execute(query).all())


def daily_totals_between(user_id: str, start: datetime, end: datetime, tz_name: str,
                         provider: str | None = None,
                         subscription_providers=None):
    """Per-local-day token / cost / request sums for the day grain.

    The local date comes from PostgreSQL (`timezone(tz_name, window_start)`),
    so the daily rows are folded in one query instead of in Python (todo 4674).
    `cost_basis` follows the same rule as `rollup_basis`: `unknown` wins, then
    `estimated` when any contribution is estimated (a real + estimated mix is
    `estimated`, never `real`), and only an all-real day is `real`. Tokens and
    requests include every provider; cost and `cost_basis` aggregate only
    non-subscription rows (todo 4918), so a subscription-only day is cost 0
    with `unknown` basis.
    """
    local_day = sa_func.cast(
        sa_func.timezone(tz_name, ModelUsageWindowEntity.window_start), Date,
    )
    all_tokens = (
        sa_func.coalesce(ModelUsageWindowEntity.input_tokens, 0)
        + sa_func.coalesce(ModelUsageWindowEntity.output_tokens, 0)
        + sa_func.coalesce(ModelUsageWindowEntity.cache_read_tokens, 0)
        + sa_func.coalesce(ModelUsageWindowEntity.cache_write_tokens, 0)
    )
    clauses = [
        ModelUsageWindowEntity.user_id == user_id,
        ModelUsageWindowEntity.window_start >= start,
        ModelUsageWindowEntity.window_start < end,
        ModelUsageWindowEntity.grain == "day",
    ]
    if provider:
        clauses.append(ModelUsageWindowEntity.provider == provider)
    subs = [name for name in (subscription_providers or ()) if isinstance(name, str)]
    if subs:
        non_subscription = ModelUsageWindowEntity.provider.notin_(subs)
        cost_sum = sa_func.sum(sa_case(
            (non_subscription, sa_func.coalesce(ModelUsageWindowEntity.cost, 0.0)),
            else_=0.0,
        ))
        basis = sa_case(
            (sa_func.count().filter(non_subscription) == 0, "unknown"),
            (
                sa_func.bool_or(ModelUsageWindowEntity.cost_basis == "unknown")
                .filter(non_subscription),
                "unknown",
            ),
            (
                sa_func.bool_or(ModelUsageWindowEntity.cost_basis == "estimated")
                .filter(non_subscription),
                "estimated",
            ),
            else_="real",
        )
    else:
        cost_sum = sa_func.sum(ModelUsageWindowEntity.cost)
        basis = sa_case(
            (sa_func.bool_or(ModelUsageWindowEntity.cost_basis == "unknown"), "unknown"),
            (sa_func.bool_or(ModelUsageWindowEntity.cost_basis == "estimated"), "estimated"),
            else_="real",
        )
    query = (
        select(
            local_day.label("usage_date"),
            sa_func.coalesce(sa_func.sum(all_tokens), 0).label("all_tokens"),
            sa_func.coalesce(cost_sum, 0.0).label("cost"),
            sa_func.coalesce(sa_func.sum(ModelUsageWindowEntity.requests), 0).label("requests"),
            basis.label("cost_basis"),
        )
        .where(*clauses)
        .group_by(local_day)
        .order_by(local_day)
    )
    with get_db() as session:
        return list(session.execute(query).all())


def period_payload_between(user_id: str, start: datetime, end: datetime,
                           granularity: str, tz_name: str,
                           provider: str | None = None,
                           limit: int = 100000):
    """Per-local-week/month model usage sums over the day grain (todo 5155).

    Folds stored day rows into one row per
    `(local period, provider, model, backend, basis, cost_basis, timed)` in one
    PostgreSQL query, where
    `timed = (throughput_tps IS NOT NULL AND output_tokens > 0)`. The local
    period is `date_trunc(granularity, timezone(tz_name, window_start))` cast to
    a date: weeks start on Monday, months on the first day. Counters, requests
    and cost sum; speed is the output-token-weighted mean over timed rows, null
    for the untimed group; `duration_ms` sums the non-null timings. `cost_basis`,
    `basis` and `timed` stay group keys so paid/unknown cost, timing bases and
    timed/untimed volume never merge.
    """
    if granularity not in ("week", "month"):
        raise ValueError(f"unsupported period granularity: {granularity!r}")
    local = sa_func.timezone(tz_name, ModelUsageWindowEntity.window_start)
    local_period = sa_func.cast(sa_func.date_trunc(granularity, local), Date)
    backend = sa_func.coalesce(ModelUsageWindowEntity.backend, "")
    basis = sa_func.coalesce(
        sa_func.nullif(ModelUsageWindowEntity.basis, ""), "ledger_rollup",
    )
    cost_basis = sa_func.coalesce(
        sa_func.nullif(ModelUsageWindowEntity.cost_basis, ""), "unknown",
    )
    timed = sa_and(
        ModelUsageWindowEntity.throughput_tps.isnot(None),
        ModelUsageWindowEntity.output_tokens > 0,
    )
    timed_output = sa_case(
        (timed, sa_func.cast(ModelUsageWindowEntity.output_tokens, Float)),
        else_=0.0,
    )
    timed_weighted = sa_case(
        (
            timed,
            ModelUsageWindowEntity.throughput_tps
            * sa_func.cast(ModelUsageWindowEntity.output_tokens, Float),
        ),
        else_=0.0,
    )
    timed_weight_sum = sa_cast(sa_func.sum(timed_weighted), Float)
    timed_output_sum = sa_cast(sa_func.sum(timed_output), Float)
    throughput = sa_case(
        (timed_output_sum > 0.0, timed_weight_sum / timed_output_sum),
        else_=sa_cast(sa_null(), Float),
    )
    clauses = [
        ModelUsageWindowEntity.user_id == user_id,
        ModelUsageWindowEntity.window_start >= start,
        ModelUsageWindowEntity.window_start < end,
        ModelUsageWindowEntity.grain == "day",
    ]
    if provider:
        clauses.append(ModelUsageWindowEntity.provider == provider)
    query = (
        select(
            local_period.label("usage_date"),
            ModelUsageWindowEntity.provider.label("provider"),
            backend.label("backend"),
            basis.label("basis"),
            ModelUsageWindowEntity.model.label("model"),
            sa_func.coalesce(sa_func.sum(ModelUsageWindowEntity.input_tokens), 0).label("input_tokens"),
            sa_func.coalesce(sa_func.sum(ModelUsageWindowEntity.output_tokens), 0).label("output_tokens"),
            sa_func.coalesce(sa_func.sum(ModelUsageWindowEntity.cache_read_tokens), 0).label("cache_read_tokens"),
            sa_func.coalesce(sa_func.sum(ModelUsageWindowEntity.cache_write_tokens), 0).label("cache_write_tokens"),
            sa_func.coalesce(sa_func.sum(ModelUsageWindowEntity.requests), 0).label("requests"),
            sa_func.sum(ModelUsageWindowEntity.duration_ms).label("duration_ms"),
            throughput.label("throughput_tps"),
            sa_func.coalesce(sa_func.sum(ModelUsageWindowEntity.cost), 0.0).label("cost"),
            cost_basis.label("cost_basis"),
            sa_func.max(ModelUsageWindowEntity.updated_at).label("synced_at"),
        )
        .where(*clauses)
        .group_by(
            local_period,
            ModelUsageWindowEntity.provider,
            ModelUsageWindowEntity.model,
            backend,
            basis,
            cost_basis,
            timed,
        )
        .order_by(
            local_period.desc(),
            ModelUsageWindowEntity.provider.asc(),
            ModelUsageWindowEntity.model.asc(),
            backend.asc(),
            basis.asc(),
            cost_basis.asc(),
            timed.desc(),
        )
        .limit(limit)
    )
    with get_db() as session:
        return list(session.execute(query).all())


def count_between(user_id: str, start: datetime, end: datetime,
                  provider: str | None = None, grain: str | None = None) -> int:
    with get_db() as session:
        query = select(sa_func.count()).select_from(ModelUsageWindowEntity).where(
            ModelUsageWindowEntity.user_id == user_id,
            ModelUsageWindowEntity.window_start >= start,
            ModelUsageWindowEntity.window_start < end,
        )
        if provider:
            query = query.where(ModelUsageWindowEntity.provider == provider)
        if grain:
            query = query.where(ModelUsageWindowEntity.grain == grain)
        return int(session.execute(query).scalar_one())


def latest_updated(user_id: str):
    with get_db() as session:
        return session.execute(
            select(sa_func.max(ModelUsageWindowEntity.updated_at)).where(
                ModelUsageWindowEntity.user_id == user_id,
            )
        ).scalar_one_or_none()


def aggregate_users_between(start: datetime, end: datetime,
                            provider: str | None = None):
    """Per-(user, cost_basis) day-grain totals for the admin summary (todo 5126).

    Rows are `(user_id, cost_basis, all_tokens, requests, cost)`. The service
    folds them per user so tokens/requests cover every row while paid cost and
    its basis come from priced rows only.
    """
    all_tokens = (
        sa_func.coalesce(ModelUsageWindowEntity.input_tokens, 0)
        + sa_func.coalesce(ModelUsageWindowEntity.output_tokens, 0)
        + sa_func.coalesce(ModelUsageWindowEntity.cache_read_tokens, 0)
        + sa_func.coalesce(ModelUsageWindowEntity.cache_write_tokens, 0)
    )
    basis = sa_func.coalesce(
        sa_func.nullif(ModelUsageWindowEntity.cost_basis, ""), "unknown",
    )
    clauses = [
        ModelUsageWindowEntity.window_start >= start,
        ModelUsageWindowEntity.window_start < end,
        ModelUsageWindowEntity.grain == "day",
    ]
    if provider:
        clauses.append(ModelUsageWindowEntity.provider == provider)
    query = (
        select(
            ModelUsageWindowEntity.user_id.label("user_id"),
            basis.label("cost_basis"),
            sa_func.coalesce(sa_func.sum(all_tokens), 0).label("all_tokens"),
            sa_func.coalesce(sa_func.sum(ModelUsageWindowEntity.requests), 0).label("requests"),
            sa_func.coalesce(sa_func.sum(ModelUsageWindowEntity.cost), 0.0).label("cost"),
        )
        .where(*clauses)
        .group_by(ModelUsageWindowEntity.user_id, basis)
        .order_by(ModelUsageWindowEntity.user_id)
    )
    with get_db() as session:
        return list(session.execute(query).all())
