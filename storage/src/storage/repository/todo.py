"""Function-based todo repository using SQLAlchemy sessions."""

from datetime import date, timedelta
from typing import Dict, List, Optional
from sqlalchemy import BigInteger, case, func, or_
from sqlalchemy.orm import defer
from storage.entity.todo import TodoEntity
from storage.entity.chat import ChatEntity
from storage.entity.chat_wakeup import ChatWakeupEntity
from storage.entity.entity_tag import EntityTagEntity
from storage.entity.dto import Todo, TodoHistoryEntry
from storage.repository import entity_tag as tag_repo
from storage.repository import tag_vocabulary as vocabulary_repo
from storage.database.base import get_db
from storage import todo_list_timing
from storage.util import apply_time_filter, local_today
from storage.todo_sla import OPEN_STATUSES

# Match web UI sort: high=0, medium=1, low=2, other=3
_PRIORITY_ORDER = case(
    (TodoEntity.priority == "high", 0),
    (TodoEntity.priority == "medium", 1),
    (TodoEntity.priority == "low", 2),
    else_=3,
)

# Explicit sidebar sort. asc is none/NULL, low, medium, high.
_EXPLICIT_SORTS = frozenset({"todo_id", "priority", "updated_at", "sla_due_at"})
_EXPLICIT_ORDERS = frozenset({"asc", "desc"})
_EXPLICIT_PRIORITY_RANK = case(
    (TodoEntity.priority == "high", 3),
    (TodoEntity.priority == "medium", 2),
    (TodoEntity.priority == "low", 1),
    else_=0,
)


def _directed(expr, order: str):
    return expr.desc() if order == "desc" else expr.asc()


def _explicit_sort_clauses(sort: str, order: str, effective_updated):
    """Pinned is applied by the caller. todo_id is ordered by length, then text.

    That is numeric order for non-negative integers without leading zeros, and
    stable for any other id. Other keys break ties by effective_updated desc,
    then the same numeric todo_id desc.
    """
    if sort not in _EXPLICIT_SORTS:
        raise ValueError(f"invalid sort: {sort}")
    if order not in _EXPLICIT_ORDERS:
        raise ValueError(f"invalid order: {order}")
    updated = func.coalesce(effective_updated, 0)
    id_len = func.length(TodoEntity.todo_id)
    if sort == "sla_due_at":
        return [_directed(TodoEntity.sla_due_at, order).nullslast(),
                _PRIORITY_ORDER.asc(), id_len.asc(), TodoEntity.todo_id.asc()]
    if sort == "todo_id":
        return [_directed(id_len, order), _directed(TodoEntity.todo_id, order)]
    primary = _directed(_EXPLICIT_PRIORITY_RANK if sort == "priority" else updated, order)
    return [primary, updated.desc(), id_len.desc(), TodoEntity.todo_id.desc()]


def _entity_to_dto(entity: TodoEntity, *, include_history: bool = True) -> Todo:
    # A summary caller must not touch the deferred column: reading it would
    # lazy-load the JSON this projection exists to skip.
    if include_history:
        history = [TodoHistoryEntry.from_dict(h) for h in (entity.history or [])]
    else:
        history = None
    return Todo(
        todo_id=entity.todo_id,
        name=entity.name,
        global_id=entity.global_id,
        desc=entity.desc,
        tags=entity.tags,
        due_date=entity.due_date,
        sla_due_at=entity.sla_due_at,
        priority=entity.priority,
        language=entity.language,
        pinned=bool(entity.pinned) if entity.pinned is not None else False,
        status=entity.status,
        machine_wait=entity.machine_wait,
        progress=entity.progress,
        completed_at=entity.completed_at,
        leader_chat=entity.leader_chat,
        leader_claimed_at=entity.leader_claimed_at,
        leader_state=entity.leader_state,
        history=history,
        created_at=entity.created_at if entity.created_at else None,
        updated_at=entity.updated_at if entity.updated_at else None,
        created_at_unix=entity.created_at_unix if entity.created_at_unix else None,
        updated_at_unix=entity.updated_at_unix if entity.updated_at_unix else None,
    )


def _entity_by_token(session, user_id: int, token: str):
    """Owner-scoped todo lookup: exact todo_id wins, then the global_id."""
    row = session.query(TodoEntity).filter_by(user_id=user_id, todo_id=token).first()
    if row is None and token:
        row = session.query(TodoEntity).filter_by(user_id=user_id, global_id=token).first()
    return row


def find_status(user_id: int, todo_id: str) -> Optional[str]:
    """Return one todo's status without loading the row body."""
    with get_db() as session:
        tokens = [{"todo_id": todo_id}]
        if todo_id:
            tokens.append({"global_id": todo_id})
        for token in tokens:
            row = session.query(TodoEntity.status).filter_by(
                user_id=user_id, **token,
            ).first()
            if row is not None:
                return row[0]
        return None


def find_language(user_id: int, todo_id: str) -> Optional[str]:
    """Return the stored per-task language for one todo without loading the row body.

    Accepts the per-user todo_id (exact match wins) or the global_id. Returns the
    raw column value so the caller owns the lenient normalization.
    """
    with get_db() as session:
        tokens = [{"todo_id": todo_id}]
        if todo_id:
            tokens.append({"global_id": todo_id})
        for token in tokens:
            row = session.query(TodoEntity.language).filter_by(user_id=user_id, **token).first()
            if row is not None:
                return row[0]
        return None


class TodoList(list):
    """List-compatible result with optional in-query trace flags, never serialized."""

    def __init__(self, todos=(), *, trace_flags=None):
        super().__init__(todos)
        self.trace_flags = trace_flags


def list_todos(
    user_id: int,
    status: Optional[str] = None,
    priority: Optional[str] = None,
    query: Optional[str] = None,
    tag: Optional[str] = None,
    on: Optional[str] = None,
    from_: Optional[str] = None,
    to: Optional[str] = None,
    created_on: Optional[str] = None,
    created_from: Optional[str] = None,
    created_to: Optional[str] = None,
    updated_on: Optional[str] = None,
    updated_from: Optional[str] = None,
    updated_to: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    include_history: bool = True,
    sort: Optional[str] = None,
    order: str = "desc",
    open: Optional[bool] = None,
    overdue: Optional[bool] = None,
) -> List[Todo]:
    with get_db() as session:
        if todo_list_timing.active():
            # Check out the connection up front so pool checkout and pre-ping
            # are timed apart from the query. The query reuses it either way.
            with todo_list_timing.stage("db_connect"):
                session.connection()
        # Per-trace max chat activity: chat.trace_id == todo.todo_id by convention.
        # Falls back to todo.updated_at_unix when a todo has no associated chat.
        selective = status in {"awaiting", "active"}
        if selective:
            trace_chats = (session.query(ChatEntity)
                           .filter(ChatEntity.user_id == user_id,
                                   ChatEntity.trace_id == TodoEntity.todo_id)
                           .correlate(TodoEntity))
            max_updated = (trace_chats.with_entities(func.max(ChatEntity.updated_at_unix))
                           .scalar_subquery().label("max_updated"))
            has_running = trace_chats.filter(ChatEntity.status == "running").exists().label("has_running")
            effective_updated = func.coalesce(max_updated, TodoEntity.updated_at_unix)
            q = session.query(TodoEntity, max_updated, has_running)
        elif sort in {"todo_id", "sla_due_at"}:
            # These explicit sorts never order by effective_updated, so skip the
            # chat aggregation entirely.
            effective_updated = TodoEntity.updated_at_unix
            q = session.query(TodoEntity)
        elif query:
            # Correlated per-row max instead of aggregating every chat row.
            trace_chats = (session.query(ChatEntity)
                           .filter(ChatEntity.user_id == user_id,
                                   ChatEntity.trace_id == TodoEntity.todo_id)
                           .correlate(TodoEntity))
            max_updated = (trace_chats.with_entities(func.max(ChatEntity.updated_at_unix))
                           .scalar_subquery().label("max_updated"))
            effective_updated = func.coalesce(max_updated, TodoEntity.updated_at_unix)
            q = session.query(TodoEntity)
        else:
            chat_max = (
                session.query(
                    ChatEntity.trace_id.label("tid"),
                    func.max(ChatEntity.updated_at_unix).label("max_updated"),
                )
                .filter(ChatEntity.user_id == user_id)
                .filter(ChatEntity.trace_id.isnot(None))
                .group_by(ChatEntity.trace_id)
                .subquery()
            )
            effective_updated = func.coalesce(chat_max.c.max_updated, TodoEntity.updated_at_unix)
            q = session.query(TodoEntity).outerjoin(chat_max, chat_max.c.tid == TodoEntity.todo_id)
        q = q.filter(TodoEntity.user_id == user_id)
        if not include_history:
            q = q.options(defer(TodoEntity.history, raiseload=True))
        if status:
            q = q.filter(TodoEntity.status == status)
        if open is not None:
            clause = TodoEntity.status.in_(OPEN_STATUSES)
            q = q.filter(clause if open else ~clause)
        if overdue is not None:
            clause = (TodoEntity.status.in_(OPEN_STATUSES)
                      & func.coalesce(TodoEntity.pinned, False).is_(False)
                      & TodoEntity.sla_due_at.isnot(None)
                      & (TodoEntity.sla_due_at < local_today().isoformat()))
            q = q.filter(clause if overdue else ~clause)
        if priority:
            q = q.filter(TodoEntity.priority == priority)
        if query:
            from storage.crypto.query import active
            if active(session, user_id):
                q = q.filter(or_(TodoEntity.todo_id == query, TodoEntity.global_id == query))
            else:
                pattern = f"%{query}%"
                q = q.filter(
                    TodoEntity.name.ilike(pattern) | TodoEntity.todo_id.ilike(pattern)
                    | TodoEntity.desc.ilike(pattern) | (TodoEntity.global_id == query)
                )
        if tag:
            tagged_ids = session.query(EntityTagEntity.entity_id).filter(
                EntityTagEntity.user_id == user_id,
                EntityTagEntity.entity_type == "todo",
                tag_repo.family_tag_clause(session, user_id, tag),
            )
            q = q.filter(TodoEntity.todo_id.in_(tagged_ids))
        if on is not None or from_ is not None or to is not None:
            q = q.filter(TodoEntity.completed_at.isnot(None))
            q = apply_time_filter(q, TodoEntity.completed_at, on=on, from_=from_, to=to)
        q = apply_time_filter(q, TodoEntity.created_at, on=created_on, from_=created_from, to=created_to)
        q = apply_time_filter(q, TodoEntity.updated_at, on=updated_on, from_=updated_from, to=updated_to)
        if sort:
            # Explicit sort replaces the status-dependent order. Pinned stays first.
            q = q.order_by(TodoEntity.pinned.desc(), *_explicit_sort_clauses(sort, order, effective_updated))
        elif status == "pending":
            # pending: two-group sorting
            # Group 0: has due_date within today + 14 days → sort by due_date ASC
            # Group 1: everything else → sort by priority ASC, effective_updated DESC
            cutoff = (date.today() + timedelta(days=14)).isoformat()
            is_soon = case(
                (TodoEntity.due_date.isnot(None) & (TodoEntity.due_date != "") & (TodoEntity.due_date <= cutoff), 0),
                else_=1,
            )
            q = q.order_by(
                TodoEntity.pinned.desc(),
                is_soon.asc(),
                case((is_soon == 0, TodoEntity.due_date), else_=None).asc(),
                case((is_soon == 1, _PRIORITY_ORDER), else_=None).asc(),
                case((is_soon == 1, effective_updated), else_=None).desc(),
            )
        elif status == "active":
            # active: due_date asc (nulls last), priority asc, effective_updated desc
            due_date_sort = func.nullif(TodoEntity.due_date, "")
            q = q.order_by(TodoEntity.pinned.desc(), due_date_sort.asc().nullslast(), _PRIORITY_ORDER.asc(), effective_updated.desc())
        else:
            # awaiting, completed, deleted, or no filter: effective_updated desc
            q = q.order_by(TodoEntity.pinned.desc(), effective_updated.desc())
        q = q.offset(offset).limit(limit)
        with todo_list_timing.stage("db_query"):
            rows = q.all()
        with todo_list_timing.stage("dto"):
            if selective:
                todos = TodoList(
                    [_entity_to_dto(row[0], include_history=include_history) for row in rows],
                    trace_flags={row[0].todo_id: {"has_running": bool(row.has_running)} for row in rows},
                )
            else:
                todos = [_entity_to_dto(row, include_history=include_history) for row in rows]
        commit_started = todo_list_timing.mark()
    todo_list_timing.add_since("db_commit_close", commit_started)
    return todos


def list_todo_ids(
    user_id: int,
    status: Optional[str] = None,
    query: Optional[str] = None,
) -> List[str]:
    with get_db() as session:
        q = session.query(TodoEntity.todo_id).filter(TodoEntity.user_id == user_id)
        if status:
            q = q.filter(TodoEntity.status == status)
        if query:
            from storage.crypto.query import active
            if active(session, user_id):
                q = q.filter(or_(TodoEntity.todo_id == query, TodoEntity.global_id == query))
            else:
                pattern = f"%{query}%"
                q = q.filter(
                    TodoEntity.name.ilike(pattern) | TodoEntity.todo_id.ilike(pattern)
                    | TodoEntity.desc.ilike(pattern) | (TodoEntity.global_id == query)
                )
        return [row[0] for row in q.all()]


def get_todo(user_id: int, todo_id: str) -> Optional[Todo]:
    with get_db() as session:
        row = _entity_by_token(session, user_id, todo_id)
        if row:
            return _entity_to_dto(row)
        return None


def lock_todo(session, user_id: int, todo_id: str):
    """Shared serialization point for todo patches and trace accept/start.

    Accepts the per-user todo_id (exact match wins) or the global_id.
    """
    for token in ([{"todo_id": todo_id}, {"global_id": todo_id}] if todo_id else [{"todo_id": todo_id}]):
        row = (session.query(TodoEntity).filter_by(user_id=user_id, **token)
               .populate_existing().with_for_update().first())
        if row is not None:
            return row
    return None


def mutate_todo(user_id: int, todo_id: str, mutate, *, lock_tags: bool = False) -> Optional[Todo]:
    with get_db() as session:
        if lock_tags:
            vocabulary_repo.lock_owner(session, user_id)
        row = lock_todo(session, user_id, todo_id)
        if row is None:
            return None
        mutate(session, row)
        session.flush()
        return _entity_to_dto(row)


def save_todo(user_id: int, todo: Todo) -> Todo:
    with get_db() as session:
        todo.tags = tag_repo.require_known_tags(session, user_id, todo.tags)
        tag_repo.sync_tags_locked(session, user_id, "todo", todo.todo_id, todo.tags)
        fields = dict(
            global_id=todo.global_id,
            name=todo.name,
            desc=todo.desc,
            tags=todo.tags,
            due_date=todo.due_date,
            sla_due_at=todo.sla_due_at,
            priority=todo.priority,
            language=todo.language,
            pinned=todo.pinned,
            status=todo.status,
            progress=todo.progress,
            completed_at=todo.completed_at,
            history=[h.to_dict() for h in (todo.history or [])],
        )
        # Creation only. Existing todos must use locked field patches.
        entity = TodoEntity(user_id=user_id, todo_id=todo.todo_id, **fields)
        session.add(entity)
        session.flush()
        return _entity_to_dto(entity)


def find_todos_by_ids(user_id: int, todo_ids: List[str]) -> dict:
    """Return {todo_id: Todo} for the given IDs."""
    with get_db() as session:
        rows = (session.query(TodoEntity)
                .filter_by(user_id=user_id)
                .filter(TodoEntity.todo_id.in_(todo_ids))
                .all())
        return {row.todo_id: _entity_to_dto(row) for row in rows}


def find_tag_rows_by_ids(user_id: int, todo_ids: List[str]) -> Dict[str, Dict]:
    """Column-projected tag hydration (v65): {todo_id: {id, title, ...}}."""
    if not todo_ids:
        return {}
    with get_db() as session:
        from storage.crypto.orm import open_projected
        rows = (
            session.query(
                TodoEntity.todo_id,
                TodoEntity.name,
                TodoEntity.enc_version,
                TodoEntity.updated_at_unix,
                TodoEntity.created_at,
                TodoEntity.updated_at,
                TodoEntity.status,
                TodoEntity.priority,
                TodoEntity.due_date,
                TodoEntity.pinned,
            )
            .filter(TodoEntity.user_id == user_id, TodoEntity.todo_id.in_(todo_ids))
            .all()
        )
        return {
            todo_id: {
                "id": todo_id,
                "title": open_projected(
                    session, user_id=user_id, table="todo", column="name", public_id=todo_id,
                    enc_version=enc_version, value=name,
                ),
                "updated_at_unix": updated_at_unix,
                "created_at": created_at,
                "updated_at": updated_at,
                "status": status,
                "priority": priority,
                "due_date": due_date,
                "pinned": bool(pinned),
            }
            for (
                todo_id, name, enc_version, updated_at_unix, created_at,
                updated_at, status, priority, due_date, pinned,
            ) in rows
        }


def list_overview_todos(user_id: int, statuses: List[str], since_unix: int,
                        limit: int) -> List[Todo]:
    """Recently updated todos for the overview's active-trace source.

    Bounded index range scan on `(user_id, status, updated_at_unix)` with the
    encrypted history deferred. Chat-active traces are merged separately.
    """
    statuses = sorted({status for status in (statuses or []) if status})
    if not statuses or limit <= 0:
        return []
    with get_db() as session:
        rows = (
            session.query(TodoEntity)
            .filter(TodoEntity.user_id == user_id)
            .filter(TodoEntity.status.in_(statuses))
            .filter(TodoEntity.updated_at_unix >= since_unix)
            .options(defer(TodoEntity.history, raiseload=True))
            .order_by(TodoEntity.updated_at_unix.desc())
            .limit(limit)
            .all()
        )
        return [_entity_to_dto(row, include_history=False) for row in rows]


def list_overview_todos_by_ids(user_id: int, todo_ids: List[str],
                               statuses: List[str]) -> List[Todo]:
    """Resolve merged active-trace candidates by ID, history deferred."""
    todo_ids = sorted({todo_id for todo_id in (todo_ids or []) if todo_id})
    statuses = sorted({status for status in (statuses or []) if status})
    if not todo_ids or not statuses:
        return []
    with get_db() as session:
        rows = (
            session.query(TodoEntity)
            .filter(TodoEntity.user_id == user_id)
            .filter(TodoEntity.todo_id.in_(todo_ids))
            .filter(TodoEntity.status.in_(statuses))
            .options(defer(TodoEntity.history, raiseload=True))
            .all()
        )
        return [_entity_to_dto(row, include_history=False) for row in rows]


def list_awaiting_todos(user_id: int, limit: int) -> List[Todo]:
    """Awaiting todos ordered by their own bounded wait-age proxy.

    Oldest `updated_at_unix` first, which is the awaiting transition time
    unless a later write bumped the row. Reaches the oldest awaiting rows
    directly instead of sharing a recency window with other sections. History
    stays deferred.
    """
    if limit <= 0:
        return []
    with get_db() as session:
        rows = (
            session.query(TodoEntity)
            .filter(TodoEntity.user_id == user_id)
            .filter(TodoEntity.status == "awaiting")
            .options(defer(TodoEntity.history, raiseload=True))
            .order_by(TodoEntity.updated_at_unix.asc())
            .limit(limit)
            .all()
        )
        return [_entity_to_dto(row, include_history=False) for row in rows]


def list_stuck_todos(user_id: int, stale_cutoff: int, now_ms: int,
                     limit: int) -> List[Todo]:
    """Active traces with no todo or chat activity before `stale_cutoff`.

    Applies the static exclusions in one bounded query: pinned goals, live
    `machine_wait`, pending/accepted wakeups, and any chat activity at or after
    the cutoff. History stays deferred.
    """
    if limit <= 0:
        return []
    with get_db() as session:
        recent_chat = (
            session.query(ChatEntity.id)
            .filter(ChatEntity.user_id == user_id,
                    ChatEntity.trace_id == TodoEntity.todo_id,
                    ChatEntity.updated_at_unix >= stale_cutoff)
            .exists()
        )
        pending_wakeup = (
            session.query(ChatWakeupEntity.id)
            .filter(ChatWakeupEntity.user_id == user_id,
                    ChatWakeupEntity.trace_id == TodoEntity.todo_id,
                    ChatWakeupEntity.status.in_(("pending", "accepted")))
            .exists()
        )
        wait_until = func.coalesce(
            func.cast(TodoEntity.machine_wait["until"].as_string(), BigInteger), 0,
        )
        rows = (
            session.query(TodoEntity)
            .filter(TodoEntity.user_id == user_id)
            .filter(TodoEntity.status == "active")
            .filter(TodoEntity.pinned.isnot(True))
            .filter(TodoEntity.updated_at_unix < stale_cutoff)
            .filter(~recent_chat)
            .filter(~pending_wakeup)
            .filter(or_(TodoEntity.machine_wait.is_(None), wait_until <= now_ms))
            .options(defer(TodoEntity.history, raiseload=True))
            .order_by(TodoEntity.updated_at_unix.asc())
            .limit(limit)
            .all()
        )
        return [_entity_to_dto(row, include_history=False) for row in rows]


def list_histories(user_id: int, todo_ids: List[str]) -> Dict[str, list]:
    """Return `{todo_id: raw history}` for the given IDs.

    Loads entities rather than columns so the tenant-crypto `load` hook opens
    the encrypted history JSON. Only the bounded overview candidate set calls
    this.
    """
    todo_ids = sorted({todo_id for todo_id in (todo_ids or []) if todo_id})
    if not todo_ids:
        return {}
    with get_db() as session:
        rows = (
            session.query(TodoEntity)
            .filter(TodoEntity.user_id == user_id)
            .filter(TodoEntity.todo_id.in_(todo_ids))
            .all()
        )
        return {row.todo_id: (row.history or []) for row in rows}


def get_all_todo_ids(user_id: int) -> List[str]:
    """Return all todo_ids for a user."""
    with get_db() as session:
        rows = session.query(TodoEntity.todo_id).filter_by(user_id=user_id).all()
        return [row[0] for row in rows]


def delete_todo(user_id: int, todo_id: str) -> bool:
    with get_db() as session:
        count = session.query(TodoEntity).filter_by(user_id=user_id, todo_id=todo_id).delete()
        session.flush()
        return count > 0


def list_open_todos(user_id: int) -> List[Todo]:
    with get_db() as session:
        rows = (session.query(TodoEntity).filter_by(user_id=user_id)
                .filter(TodoEntity.status.in_(OPEN_STATUSES))
                .options(defer(TodoEntity.history, raiseload=True)).all())
        return [_entity_to_dto(row, include_history=False) for row in rows]


def list_open_todo_user_ids() -> List[int]:
    with get_db() as session:
        return [row[0] for row in session.query(TodoEntity.user_id)
                .filter(TodoEntity.status.in_(OPEN_STATUSES)).distinct().all()]
