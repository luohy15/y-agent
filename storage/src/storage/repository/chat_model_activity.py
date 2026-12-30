"""Repository for per-chat, per-session usage activity (todo 5146)."""

from datetime import datetime, timezone

from sqlalchemy import case as sa_case
from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from storage.database.base import get_db
from storage.entity.chat_model_activity import ChatModelActivityEntity
from storage.util import get_unix_timestamp, get_utc_iso8601_timestamp

REQUEST_COLUMNS = (
    "requests",
    "requests_with_prompt",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "missing_input_tokens",
    "missing_output_tokens",
    "missing_cache_read_tokens",
    "missing_cache_write_tokens",
    "duration_ms",
)

CUMULATIVE_COLUMNS = (
    "cumulative_input_tokens",
    "cumulative_output_tokens",
    "cumulative_cache_read_tokens",
    "cumulative_cache_write_tokens",
)

LATEST_COLUMNS = (
    "latest_input_tokens",
    "latest_output_tokens",
    "latest_cache_read_tokens",
    "latest_cache_write_tokens",
    "latest_observed_at",
    "latest_request_id",
)

_LOOKUP_TIMEOUT = "250ms"


def _base_values(user_id: int, chat_id: str, session_id: str) -> dict:
    stamp = get_utc_iso8601_timestamp()
    return {
        "user_id": user_id,
        "chat_id": chat_id,
        "session_id": session_id,
        "created_at": stamp,
        "updated_at": stamp,
        "created_at_unix": get_unix_timestamp(),
        "updated_at_unix": get_unix_timestamp(),
    }


def _dialect_insert(session):
    dialect = session.get_bind().dialect.name
    return (pg_insert if dialect == "postgresql" else sqlite_insert), dialect


def _stamp_values() -> dict:
    return {
        "updated_at": get_utc_iso8601_timestamp(),
        "updated_at_unix": get_unix_timestamp(),
    }


def upsert_request_aggregates(user_id: int, chat_id: str, session_id: str,
                              agg: dict) -> None:
    """Write the request-level aggregate columns without touching turn fields."""
    with get_db() as session:
        insert, _dialect = _dialect_insert(session)
        values = _base_values(user_id, chat_id, session_id)
        values["turns"] = 0
        values.update({name: int(agg.get(name) or 0) for name in REQUEST_COLUMNS})
        values.update(_stamp_values())
        stmt = insert(ChatModelActivityEntity).values(**values)
        stmt = stmt.on_conflict_do_update(
            index_elements=["user_id", "chat_id", "session_id"],
            set_={
                **{name: getattr(stmt.excluded, name) for name in REQUEST_COLUMNS},
                **_stamp_values(),
            },
        )
        session.execute(stmt)
        session.flush()


def upsert_turn(user_id: int, chat_id: str, session_id: str, *,
                turns: int = 0,
                cumulative_total: dict | None = None,
                cumulative_delta: dict | None = None,
                prompts: list[int] | None = None,
                has_latest: bool = False,
                latest: dict | None = None,
                latest_observed_at: datetime | None = None,
                latest_request_id: str | None = None) -> None:
    """Write the turn/latest/cumulative columns without touching request fields."""
    prompts = [int(value) for value in (prompts or []) if value is not None]
    latest = latest or {}
    observed_at = None
    if has_latest and isinstance(latest_observed_at, datetime):
        observed_at = latest_observed_at if latest_observed_at.tzinfo else latest_observed_at.replace(tzinfo=timezone.utc)
    with get_db() as session:
        insert, _dialect = _dialect_insert(session)
        values = _base_values(user_id, chat_id, session_id)
        values.update({name: 0 for name in REQUEST_COLUMNS})
        values["turns"] = int(turns or 0)
        values["startup_prompt_tokens"] = prompts[0] if prompts else None
        values["peak_prompt_tokens"] = max(prompts) if prompts else None
        for name in CUMULATIVE_COLUMNS:
            values[name] = None
        if cumulative_total is not None:
            for name in CUMULATIVE_COLUMNS:
                values[name] = cumulative_total.get(name)
        elif cumulative_delta is not None:
            for name in CUMULATIVE_COLUMNS:
                values[name] = cumulative_delta.get(name)
        for name in LATEST_COLUMNS:
            values[name] = None
        if has_latest:
            for name in ("latest_input_tokens", "latest_output_tokens",
                         "latest_cache_read_tokens", "latest_cache_write_tokens"):
                values[name] = latest.get(name)
            values["latest_observed_at"] = observed_at
            values["latest_request_id"] = latest_request_id
        values.update(_stamp_values())
        stmt = insert(ChatModelActivityEntity).values(**values)
        excluded = stmt.excluded
        existing = ChatModelActivityEntity

        def _null_max(left, right):
            return sa_case(
                (left.is_(None), right),
                (right.is_(None), left),
                (right > left, right),
                else_=left,
            )

        update = {
            "turns": existing.turns + excluded.turns,
            "startup_prompt_tokens": sa_case(
                (existing.startup_prompt_tokens.is_(None), excluded.startup_prompt_tokens),
                else_=existing.startup_prompt_tokens,
            ),
            "peak_prompt_tokens": _null_max(existing.peak_prompt_tokens, excluded.peak_prompt_tokens),
            **_stamp_values(),
        }
        if cumulative_total is not None:
            for name in CUMULATIVE_COLUMNS:
                col = getattr(existing, name)
                ex = getattr(excluded, name)
                update[name] = sa_case((ex.is_(None), col), else_=ex)
        elif cumulative_delta is not None:
            for name in CUMULATIVE_COLUMNS:
                col = getattr(existing, name)
                ex = getattr(excluded, name)
                update[name] = sa_case(
                    (ex.is_(None), col),
                    (col.is_(None), ex),
                    else_=col + ex,
                )
        if has_latest:
            for name in LATEST_COLUMNS:
                update[name] = getattr(excluded, name)
        stmt = stmt.on_conflict_do_update(
            index_elements=["user_id", "chat_id", "session_id"],
            set_=update,
        )
        session.execute(stmt)
        session.flush()


def set_latest_request_id(user_id: int, chat_id: str, session_id: str,
                          request_id: str) -> None:
    with get_db() as session:
        session.execute(
            update(ChatModelActivityEntity).where(
                ChatModelActivityEntity.user_id == user_id,
                ChatModelActivityEntity.chat_id == chat_id,
                ChatModelActivityEntity.session_id == session_id,
            ).values(latest_request_id=request_id, **_stamp_values())
        )
        session.flush()


def _row_dict(row) -> dict:
    return {
        "id": row.id,
        "user_id": row.user_id,
        "chat_id": row.chat_id,
        "session_id": row.session_id or "",
        "turns": int(row.turns or 0),
        "requests": int(row.requests or 0),
        "requests_with_prompt": int(row.requests_with_prompt or 0),
        "input_tokens": int(row.input_tokens or 0),
        "output_tokens": int(row.output_tokens or 0),
        "cache_read_tokens": int(row.cache_read_tokens or 0),
        "cache_write_tokens": int(row.cache_write_tokens or 0),
        "missing_input_tokens": int(row.missing_input_tokens or 0),
        "missing_output_tokens": int(row.missing_output_tokens or 0),
        "missing_cache_read_tokens": int(row.missing_cache_read_tokens or 0),
        "missing_cache_write_tokens": int(row.missing_cache_write_tokens or 0),
        "duration_ms": int(row.duration_ms or 0),
        "startup_prompt_tokens": row.startup_prompt_tokens,
        "peak_prompt_tokens": row.peak_prompt_tokens,
        "latest_input_tokens": row.latest_input_tokens,
        "latest_output_tokens": row.latest_output_tokens,
        "latest_cache_read_tokens": row.latest_cache_read_tokens,
        "latest_cache_write_tokens": row.latest_cache_write_tokens,
        "latest_observed_at": row.latest_observed_at,
        "latest_request_id": row.latest_request_id,
        "cumulative_input_tokens": row.cumulative_input_tokens,
        "cumulative_output_tokens": row.cumulative_output_tokens,
        "cumulative_cache_read_tokens": row.cumulative_cache_read_tokens,
        "cumulative_cache_write_tokens": row.cumulative_cache_write_tokens,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "created_at_unix": row.created_at_unix,
        "updated_at_unix": row.updated_at_unix,
    }


def get_session(user_id: int, chat_id: str, session_id: str) -> dict | None:
    with get_db() as session:
        row = session.scalars(
            select(ChatModelActivityEntity).where(
                ChatModelActivityEntity.user_id == user_id,
                ChatModelActivityEntity.chat_id == chat_id,
                ChatModelActivityEntity.session_id == session_id,
            )
        ).first()
        return _row_dict(row) if row is not None else None


def get_chat_rows(user_id: int, chat_id: str) -> list[dict]:
    with get_db() as session:
        rows = session.scalars(
            select(ChatModelActivityEntity).where(
                ChatModelActivityEntity.user_id == user_id,
                ChatModelActivityEntity.chat_id == chat_id,
            ).order_by(ChatModelActivityEntity.id.asc())
        ).all()
        return [_row_dict(row) for row in rows]


def rows_for_chats(user_id: int, chat_ids: list[str]) -> list[dict]:
    if not chat_ids:
        return []
    with get_db() as session:
        rows = session.scalars(
            select(ChatModelActivityEntity).where(
                ChatModelActivityEntity.user_id == user_id,
                ChatModelActivityEntity.chat_id.in_(chat_ids),
            ).order_by(ChatModelActivityEntity.chat_id.asc(), ChatModelActivityEntity.id.asc())
        ).all()
        return [_row_dict(row) for row in rows]


def latest_for_chat(user_id: int, chat_id: str) -> dict | None:
    """Column-projected latest observed activity for chat detail (todo 5216)."""
    with get_db() as session:
        row = session.execute(
            select(
                ChatModelActivityEntity.id,
                ChatModelActivityEntity.latest_input_tokens,
                ChatModelActivityEntity.latest_output_tokens,
                ChatModelActivityEntity.latest_cache_read_tokens,
                ChatModelActivityEntity.latest_cache_write_tokens,
                ChatModelActivityEntity.latest_observed_at,
            ).where(
                ChatModelActivityEntity.user_id == user_id,
                ChatModelActivityEntity.chat_id == chat_id,
                ChatModelActivityEntity.latest_observed_at.isnot(None),
            ).order_by(ChatModelActivityEntity.latest_observed_at.desc(),
                       ChatModelActivityEntity.id.desc()).limit(1)
        ).first()
        if row is None:
            return None
        return {
            "id": row.id,
            "latest_input_tokens": row.latest_input_tokens,
            "latest_output_tokens": row.latest_output_tokens,
            "latest_cache_read_tokens": row.latest_cache_read_tokens,
            "latest_cache_write_tokens": row.latest_cache_write_tokens,
            "latest_observed_at": row.latest_observed_at,
        }


def chat_has_usage(user_id: int, chat_id: str) -> bool:
    with get_db() as session:
        row = session.scalars(
            select(ChatModelActivityEntity.id).where(
                ChatModelActivityEntity.user_id == user_id,
                ChatModelActivityEntity.chat_id == chat_id,
                (ChatModelActivityEntity.requests > 0)
                | ChatModelActivityEntity.latest_observed_at.isnot(None),
            ).limit(1)
        ).first()
        return row is not None


def _latest_session_rows(session, user_id: int, chat_id: str, session_id: str):
    query = select(
        ChatModelActivityEntity.latest_request_id,
        ChatModelActivityEntity.latest_observed_at,
        ChatModelActivityEntity.latest_input_tokens,
        ChatModelActivityEntity.latest_cache_read_tokens,
        ChatModelActivityEntity.latest_cache_write_tokens,
        ChatModelActivityEntity.session_id,
        ChatModelActivityEntity.chat_id,
    ).where(
        ChatModelActivityEntity.user_id == user_id,
        ChatModelActivityEntity.chat_id == chat_id,
        ChatModelActivityEntity.session_id == session_id,
    )
    return list(session.execute(query).all())


def latest_session_for_gate(user_id: int, chat_id: str, session_id: str, session=None):
    """Bounded read of one session's latest fields for the resume-gate fallback."""
    from loguru import logger

    if session is None:
        with get_db() as owned:
            return latest_session_for_gate(user_id, chat_id, session_id, session=owned)
    dialect = session.get_bind().dialect.name
    if dialect != "postgresql":
        rows = _latest_session_rows(session, user_id, chat_id, session_id)
        return rows[0] if rows else None
    nested = session.begin_nested()
    try:
        previous = session.execute(text("SELECT current_setting('statement_timeout')")).scalar()
        session.execute(
            text("SELECT set_config('statement_timeout', :timeout, true)"),
            {"timeout": _LOOKUP_TIMEOUT},
        )
        rows = _latest_session_rows(session, user_id, chat_id, session_id)
        session.execute(
            text("SELECT set_config('statement_timeout', :timeout, true)"),
            {"timeout": previous if previous else "0"},
        )
        nested.commit()
        return rows[0] if rows else None
    except Exception:
        nested.rollback()
        logger.warning("resume_gate activity lookup failed: activity_lookup_failed")
        return None
