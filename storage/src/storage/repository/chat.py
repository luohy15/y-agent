"""Chat repository using SQLAlchemy ORM."""

import asyncio
import json
import time
from contextlib import nullcontext
from typing import Callable, Dict, List, Optional, Tuple
from dataclasses import dataclass

from loguru import logger
from sqlalchemy import and_, case, false, func, or_, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import defer, load_only
from sqlalchemy.orm.attributes import flag_modified

from storage.entity.chat import ChatEntity, ChatVoiceMessageEntity
from storage.entity.user import UserEntity  # noqa: F401 - needed for ChatEntity FK resolution
from storage.entity.dto import Chat
from storage.database.base import get_db
from storage.util import apply_time_filter
from storage.role import ENTRY_ROLE, ROOT_ROLE, ROLES, effective_role, legacy_topic_to_role, validate_role


# Closed sort surface for list_chats (todo 3152). Defaults preserve the
# historical pure-recency order from todo 3141.
CHAT_SORT_BY_UPDATED_AT = "updated_at"
CHAT_SORT_BY_CREATED_AT = "created_at"
CHAT_SORT_ORDER_ASC = "asc"
CHAT_SORT_ORDER_DESC = "desc"
CHAT_SORT_BY_VALUES = frozenset({CHAT_SORT_BY_UPDATED_AT, CHAT_SORT_BY_CREATED_AT})
CHAT_SORT_ORDER_VALUES = frozenset({CHAT_SORT_ORDER_ASC, CHAT_SORT_ORDER_DESC})
DEFAULT_CHAT_SORT_BY = CHAT_SORT_BY_UPDATED_AT
DEFAULT_CHAT_SORT_ORDER = CHAT_SORT_ORDER_DESC

# Persistent Manager identities (todo 4959, tag-unified in todo 5051, default
# sentinel in todo 5223): the default root manager (`@default`) and one root
# manager per registered tag. `general` is an ordinary tag. Legacy NULL
# manager rows read as `@default`.
DEFAULT_MANAGER_IDENTITY = "@default"


def effective_manager_identity(role, topic, manager_identity) -> str:
    """Effective Manager identity, or "" when the row never was a manager.

    Legacy NULL manager rows (including archived ones) read as `@default`;
    released tag rows keep their tag for history.
    """
    if manager_identity:
        return manager_identity
    if effective_role(role, topic) == ROOT_ROLE or topic == "manager-archived":
        return DEFAULT_MANAGER_IDENTITY
    return ""


def manager_identity_tag(identity: str) -> str:
    """Bare tag for a tag Manager identity; "" for default/non-root."""
    if not identity or identity == DEFAULT_MANAGER_IDENTITY:
        return ""
    return identity


def is_default_manager(chat) -> bool:
    """Whether the DTO is the default root Manager (legacy NULL reads default).

    The single predicate for every gateway/IM delivery boundary (todo 4959):
    tag Managers stay web-only.
    """
    return (
        getattr(chat, "role", None) == ROOT_ROLE
        and (getattr(chat, "manager_identity", None) or DEFAULT_MANAGER_IDENTITY)
        == DEFAULT_MANAGER_IDENTITY
    )


def _manager_identity_clause(identity: str):
    """Match every row of an identity, including released history rows."""
    if identity == DEFAULT_MANAGER_IDENTITY:
        return or_(
            ChatEntity.manager_identity == DEFAULT_MANAGER_IDENTITY,
            and_(ChatEntity.manager_identity.is_(None),
                 or_(effective_role_expr(ROOT_ROLE), ChatEntity.topic == "manager-archived")),
        )
    return ChatEntity.manager_identity == identity


def _active_manager_identity_clause(identity: str):
    """Match the active root identity; legacy NULL manager rows are default."""
    if identity == DEFAULT_MANAGER_IDENTITY:
        return or_(ChatEntity.manager_identity.is_(None),
                   ChatEntity.manager_identity == DEFAULT_MANAGER_IDENTITY)
    return ChatEntity.manager_identity == identity


class ChatIdCollision(Exception):
    """Raised when creating a chat would overwrite an existing (user_id, chat_id)."""

    def __init__(self, user_id: int, chat_id: str):
        self.user_id = user_id
        self.chat_id = chat_id
        super().__init__(f"chat_id {chat_id!r} already exists for user_id={user_id}")


def resolve_chat_list_order(
    sort_by: Optional[str] = None,
    sort_order: Optional[str] = None,
) -> Tuple[str, str]:
    """Normalize and validate list_chats sort parameters.

    Returns (sort_by, sort_order). None/empty inputs resolve to the defaults
    (updated_at, desc). Unknown values raise ValueError so callers can map them
    to a 422 at the module API edge.
    """
    by = DEFAULT_CHAT_SORT_BY if sort_by is None or sort_by == "" else sort_by
    order = DEFAULT_CHAT_SORT_ORDER if sort_order is None or sort_order == "" else sort_order
    if by not in CHAT_SORT_BY_VALUES:
        raise ValueError(
            f"sort_by must be one of {sorted(CHAT_SORT_BY_VALUES)}, got {sort_by!r}"
        )
    if order not in CHAT_SORT_ORDER_VALUES:
        raise ValueError(
            f"sort_order must be one of {sorted(CHAT_SORT_ORDER_VALUES)}, got {sort_order!r}"
        )
    return by, order


@dataclass
class ChatSummary:
    chat_id: str
    title: str
    created_at: str
    updated_at: str
    topic: str = ""
    role: str = ""
    skill: str = ""
    trace_id: str = ""
    routine_id: str = ""
    routine_name: str = ""
    backend: str = ""
    bot_name: str = ""
    tier: str = ""
    # Empty means the default node; stored values mirror chat.execution_target.
    execution_target: str = ""
    created_at_unix: int = 0
    updated_at_unix: int = 0
    status: str = "idle"
    needs_attention: bool = False
    manager_identity: str = ""
    manager_tag: str = ""
    # Empty on ordinary chats; imported archive provenance (todo 4988).
    origin: str = ""


@dataclass
class PhaseWorkerRow:
    chat: Chat
    topic: Optional[str]
    status: str
    updated_at: str
    updated_at_unix: int


def effective_role_expr(role):
    """Indexed predicate equivalent to effective_role for a requested role."""
    validate_role(role)
    if role is None:
        return ~or_(*(effective_role_expr(value) for value in sorted(ROLES)))
    legacy_topics = [value for value in (*sorted(ROLES), "dev")
                     if legacy_topic_to_role(value) == role]
    return and_(
        or_(ChatEntity.topic.is_(None), ~ChatEntity.topic.like("%-archived")),
        or_(and_(ChatEntity.role.isnot(None), ChatEntity.role == role),
            and_(ChatEntity.role.is_(None), ChatEntity.topic.isnot(None), ChatEntity.topic.in_(legacy_topics))),
    )


def default_chat_list_filter():
    """Default list/search predicate: exclude entry chats (NULL roles stay listed)."""
    return or_(ChatEntity.role.is_(None), ChatEntity.role != ENTRY_ROLE)


def _chat_tag_clause(session, user_id: int, tag: str):
    """Exact tag on the chat's trace todo OR on the chat itself (todo 4959).

    Module Manager sessions carry the canonical module tag as a `chat`
    entity_tag, while trace chats inherit their todo's tag through trace_id.
    The tagged ids are materialized first so the chat query filters with
    literal `IN` lists and the planner can use the chat indexes (todo 4980)
    instead of scanning `idx_chat_user_updated` with hashed SubPlans.
    """
    from storage.entity.entity_tag import EntityTagEntity
    from storage.repository.entity_tag import family_tag_clause
    tag_clause = family_tag_clause(session, user_id, tag)
    tagged_trace_ids = [
        row.entity_id for row in session.query(EntityTagEntity.entity_id).filter(
            EntityTagEntity.user_id == user_id,
            EntityTagEntity.entity_type == "todo",
            tag_clause,
        ).all()
    ]
    tagged_chat_ids = [
        row.entity_id for row in session.query(EntityTagEntity.entity_id).filter(
            EntityTagEntity.user_id == user_id,
            EntityTagEntity.entity_type == "chat",
            tag_clause,
        ).all()
    ]
    clauses = []
    if tagged_trace_ids:
        clauses.append(ChatEntity.trace_id.in_(tagged_trace_ids))
    if tagged_chat_ids:
        clauses.append(ChatEntity.chat_id.in_(tagged_chat_ids))
    if not clauses:
        return false()
    if len(clauses) == 1:
        return clauses[0]
    return or_(*clauses)


def _trace_filter_clause(trace_id: str, linked_chat_ids: List[str]):
    """Trace predicate with optional linked archive chats (todo 5016).

    Linked chat ids are materialized by the caller into a Python list so the
    planner can index each branch (`idx_chat_user_trace_updated` and
    `chat_user_id_chat_id_key`) via BitmapOr instead of scanning
    `idx_chat_user_updated` with a hashed SubPlan (todo 4980 pattern). An
    empty list keeps the plain `trace_id` predicate.
    """
    if not linked_chat_ids:
        return ChatEntity.trace_id == trace_id
    return or_(
        ChatEntity.trace_id == trace_id,
        ChatEntity.chat_id.in_(linked_chat_ids),
    )


def _entity_to_chat(entity: ChatEntity) -> Chat:
    """Hydrate the Chat DTO from `json_content`, then apply the promoted columns.

    Fields promoted to real columns exist twice: once inside the `json_content`
    blob (written by `Chat.to_dict`) and once as a column. The column is always
    the write target (`_save_chat_*_sync`), so it is the side that SQL can
    reach — which means a promoted field MUST be re-read here or a manual
    migration that rewrites the column silently does nothing at runtime.

    `external_id` is read **unconditionally**: NULL is a meaningful value
    ("this chat has no resumable backend session"), so it cannot fall back to
    the blob's stale copy the way the metadata fields below do. That fallback
    is exactly what made migration 2930_drop_non_claude_code_backends.sql
    ineffective: it NULLed the column on the 999 chats it repointed, the blob
    kept the foreign codex/grok session id on the 983 of them that had one, and
    every one of those relaunched `claude -p -r <foreign-uuid>` and died.
    """
    chat = Chat.from_dict(json.loads(entity.json_content))
    # Unconditional: NULL means "no resumable session", not "not promoted yet".
    chat.external_id = entity.external_id or None
    chat.role = effective_role(entity.role, entity.topic)
    chat.topic = entity.topic
    if entity.trace_id is not None:
        chat.trace_id = entity.trace_id
    if entity.backend is not None:
        chat.backend = entity.backend
    # Unconditional: NULL means unpinned, and must beat a stale blob copy.
    chat.backend_version = entity.backend_version
    chat.backend_version_launched = entity.backend_version_launched
    if entity.bot_name is not None:
        chat.bot_name = entity.bot_name
    if entity.tier is not None:
        chat.tier = entity.tier
    if entity.skill is not None:
        chat.skill = entity.skill
    if entity.routine_id is not None:
        chat.routine_id = entity.routine_id
    # Unconditional: NULL means ec2, and must beat a stale copy in the blob.
    chat.execution_target = entity.execution_target
    # Same rule: the failover pin (NULL = hashed route) is a column fact.
    chat.provider_route = entity.provider_route
    # NULL means a legacy inline client with no action manifest id.
    chat.inline_action = entity.inline_action
    # Column fact: NULL on non-root chats and legacy manager rows (read as general).
    chat.manager_identity = entity.manager_identity
    # Column fact: NULL on ordinary chats; imported archive provenance (todo 4988).
    chat.origin = entity.origin
    return chat


def _list_chats_sync(
    user_id: int,
    limit: int = 10,
    query: Optional[str] = None,
    offset: int = 0,
    trace_id: Optional[str] = None,
    include_linked: bool = False,
    include_entry_history: bool = False,
    topic: Optional[str] = None,
    role: Optional[str] = None,
    skill: Optional[str] = None,
    tier: Optional[str] = None,
    bot_name: Optional[str] = None,
    status: Optional[str] = None,
    routine_id: Optional[str] = None,
    routine_name: Optional[str] = None,
    routine_only: Optional[bool] = None,
    identity: Optional[str] = None,
    tag: Optional[str] = None,
    trace_tag: Optional[str] = None,
    on: Optional[str] = None,
    from_: Optional[str] = None,
    to: Optional[str] = None,
    created_on: Optional[str] = None,
    created_from: Optional[str] = None,
    created_to: Optional[str] = None,
    updated_on: Optional[str] = None,
    updated_from: Optional[str] = None,
    updated_to: Optional[str] = None,
    sort_by: Optional[str] = None,
    sort_order: Optional[str] = None,
) -> List[ChatSummary]:
    if role is not None and role not in ROLES:
        return []
    sort_by, sort_order = resolve_chat_list_order(sort_by, sort_order)
    with get_db() as session:
        q = (
            session.query(ChatEntity)
            .filter_by(user_id=user_id)
            .options(
                load_only(
                    ChatEntity.id,
                    ChatEntity.chat_id,
                    ChatEntity.title,
                    ChatEntity.created_at,
                    ChatEntity.updated_at,
                    ChatEntity.created_at_unix,
                    ChatEntity.updated_at_unix,
                    ChatEntity.topic,
                    ChatEntity.role,
                    ChatEntity.manager_identity,
                    ChatEntity.skill,
                    ChatEntity.trace_id,
                    ChatEntity.origin,
                    ChatEntity.routine_id,
                    ChatEntity.backend,
                    ChatEntity.bot_name,
                    ChatEntity.tier,
                    ChatEntity.execution_target,
                    ChatEntity.status,
                    ChatEntity.needs_attention,
                    ChatEntity.enc_version,
                )
            )
        )
        query = query.strip() if query else ""
        # One tag predicate for both `y chat list` and `y chat search` (todo
        # 4651 round 3): an exact tag on the todo of the chat's trace, merged
        # with the chat's own entity_tag for module Manager sessions (todo
        # 4959). `trace_tag` is the v45 name, retained for module builds that
        # are still rollback-reachable.
        for tag_value in (tag, trace_tag):
            if tag_value:
                q = q.filter(_chat_tag_clause(session, user_id, tag_value))
        if trace_id:
            if include_linked:
                # Opt-in (todo 4988): imported archive chats carry no trace_id
                # and are associated to a todo only through chat_todo_link.
                # Default list_chats semantics stay trace_id-only.
                from storage.entity.chat_todo_link import ChatTodoLinkEntity
                linked_chat_ids = [
                    row.chat_id for row in session.query(ChatTodoLinkEntity.chat_id).filter_by(
                        user_id=user_id, todo_id=trace_id,
                    ).all()
                ]
                q = q.filter(_trace_filter_clause(trace_id, linked_chat_ids))
            else:
                q = q.filter(ChatEntity.trace_id == trace_id)
        if role:
            q = q.filter(effective_role_expr(role))
        else:
            q = q.filter(default_chat_list_filter())
        if role == ENTRY_ROLE and not include_entry_history:
            # Entry chats may split into historical rows; every entry surface
            # exposes only the latest one (updated_at desc, deterministic id tiebreak).
            # Opt-in (todo 5274) include_entry_history returns every entry row.
            latest_entry_id = (
                session.query(ChatEntity.id)
                .filter_by(user_id=user_id)
                .filter(effective_role_expr(ENTRY_ROLE))
                .order_by(ChatEntity.updated_at.desc(), ChatEntity.chat_id.desc())
                .limit(1)
                .scalar_subquery()
            )
            q = q.filter(ChatEntity.id == latest_entry_id)
        if identity:
            q = q.filter(_manager_identity_clause(identity))
        if topic:
            q = q.filter(ChatEntity.topic == topic)
        if skill:
            q = q.filter(ChatEntity.skill == skill)
        if tier:
            q = q.filter(ChatEntity.tier == tier)
        if bot_name:
            q = q.filter(ChatEntity.bot_name == bot_name)
        # Chats store routine_id. A name filter is a subquery, and the display
        # name is looked up only for the ids on the returned page.
        from storage.entity.routine import RoutineEntity
        if routine_id:
            q = q.filter(ChatEntity.routine_id == routine_id)
        if routine_name:
            from storage.crypto.query import active
            if active(session, user_id):
                named_ids = [
                    row.routine_id for row in session.query(RoutineEntity).filter_by(user_id=user_id).all()
                    if row.name == routine_name
                ]
            else:
                named_ids = session.query(RoutineEntity.routine_id).filter(
                    RoutineEntity.user_id == user_id,
                    RoutineEntity.name == routine_name,
                )
            q = q.filter(ChatEntity.routine_id.in_(named_ids))
        if routine_only:
            q = q.filter(ChatEntity.routine_id.isnot(None), ChatEntity.routine_id != "")
        if status:
            q = q.filter(ChatEntity.status == status)
        q = apply_time_filter(q, ChatEntity.updated_at, on=on, from_=from_, to=to)
        q = apply_time_filter(q, ChatEntity.created_at, on=created_on, from_=created_from, to=created_to)
        q = apply_time_filter(q, ChatEntity.updated_at, on=updated_on, from_=updated_from, to=updated_to)
        rows = None
        if query:
            from storage.crypto.query import active
            if active(session, user_id):
                q = q.filter(ChatEntity.chat_id == query)
            else:
                # Exact chat_id lookup first (todo 4980): the (user_id, chat_id)
                # unique index resolves a hex id in well under a millisecond,
                # while the pg_bigm text branches below scan many `search_text`
                # candidates. Only a miss falls back to text search; a hit still
                # passes every other filter applied above.
                exact_row = q.filter(ChatEntity.chat_id == query).first()
                if exact_row is not None and offset == 0 and limit > 0:
                    rows = [exact_row]
                else:
                    # Case-insensitive substring search down the pg_bigm GIN
                    # expression indexes (migration 4688): pg_bigm covers 2+
                    # character patterns including CJK, which pg_trgm could not.
                    # Its opclass serves LIKE, not ILIKE, so lowercase the column
                    # and the pattern here. The `chat_id` branch lets all three
                    # branches stay indexable so the planner combines them with a
                    # BitmapOr; dropping it turns a sparse 2-character CJK term
                    # back into a full scan.
                    pattern = f"%{query.lower()}%"
                    q = q.filter(or_(
                        func.lower(ChatEntity.title).like(pattern),
                        func.lower(ChatEntity.search_text).like(pattern),
                        ChatEntity.chat_id == query,
                    ))
        # Ordering is applied after every filter and before offset/limit so
        # pagination is globally correct for the selected mode (todo 3152).
        # Internal id is the deterministic tiebreaker in the same direction as
        # the chosen timestamp. Attention flags remain display-only.
        #
        # created_at_unix is NULL on a large historical cohort (pre ~2026-02-12).
        # Postgres sorts NULLS FIRST under DESC, which would put those rows at
        # the top of "Created ↓". Apply NULLS LAST only on the created_at
        # branch so unknown-created rows sink in both directions; leave the
        # updated_at branch byte-identical so idx_chat_user_updated stays
        # usable (updated_at_unix has zero NULLs in production).
        if sort_by == CHAT_SORT_BY_CREATED_AT:
            ts_col = ChatEntity.created_at_unix
            if sort_order == CHAT_SORT_ORDER_ASC:
                order_clauses = (ts_col.asc().nullslast(), ChatEntity.id.asc())
            else:
                order_clauses = (ts_col.desc().nullslast(), ChatEntity.id.desc())
        else:
            ts_col = ChatEntity.updated_at_unix
            if sort_order == CHAT_SORT_ORDER_ASC:
                order_clauses = (ts_col.asc(), ChatEntity.id.asc())
            else:
                order_clauses = (ts_col.desc(), ChatEntity.id.desc())
        if rows is None:
            rows = (q.order_by(*order_clauses)
                     .offset(offset)
                     .limit(limit)
                     .all())
        page_routine_ids = [row.routine_id for row in rows if row.routine_id]
        routine_name_by_id = {}
        if page_routine_ids:
            from storage.crypto.orm import open_projected
            routine_name_by_id = {
                r_id: open_projected(
                    session, user_id=user_id, table="routine", column="name", public_id=r_id,
                    enc_version=enc_version, value=r_name,
                ) or ""
                for r_id, r_name, enc_version in session.query(
                    RoutineEntity.routine_id, RoutineEntity.name, RoutineEntity.enc_version
                ).filter(
                    RoutineEntity.user_id == user_id,
                    RoutineEntity.routine_id.in_(page_routine_ids),
                ).all()
            }
        summaries = []
        for row in rows:
            manager_identity = effective_manager_identity(
                row.role, row.topic, row.manager_identity,
            )
            summaries.append(ChatSummary(
                chat_id=row.chat_id,
                title=row.title or "",
                created_at=row.created_at or "",
                updated_at=row.updated_at or "",
                topic=row.topic or "",
                role=effective_role(row.role, row.topic) or "",
                skill=row.skill or "",
                trace_id=row.trace_id or "",
                routine_id=row.routine_id or "",
                routine_name=routine_name_by_id.get(row.routine_id or "", ""),
                backend=row.backend or "",
                bot_name=row.bot_name or "",
                tier=row.tier or "",
                execution_target=row.execution_target or "",
                status=row.status or "idle",
                needs_attention=bool(row.needs_attention),
                manager_identity=manager_identity,
                manager_tag=manager_identity_tag(manager_identity),
                origin=row.origin or "",
            ))
        return summaries


async def list_chats(
    user_id: int,
    limit: int = 10,
    query: Optional[str] = None,
    offset: int = 0,
    trace_id: Optional[str] = None,
    include_linked: bool = False,
    include_entry_history: bool = False,
    topic: Optional[str] = None,
    role: Optional[str] = None,
    skill: Optional[str] = None,
    tier: Optional[str] = None,
    bot_name: Optional[str] = None,
    status: Optional[str] = None,
    routine_id: Optional[str] = None,
    routine_name: Optional[str] = None,
    routine_only: Optional[bool] = None,
    identity: Optional[str] = None,
    tag: Optional[str] = None,
    trace_tag: Optional[str] = None,
    on: Optional[str] = None,
    from_: Optional[str] = None,
    to: Optional[str] = None,
    created_on: Optional[str] = None,
    created_from: Optional[str] = None,
    created_to: Optional[str] = None,
    updated_on: Optional[str] = None,
    updated_from: Optional[str] = None,
    updated_to: Optional[str] = None,
    sort_by: Optional[str] = None,
    sort_order: Optional[str] = None,
) -> List[ChatSummary]:
    return await asyncio.to_thread(
        _list_chats_sync,
        user_id,
        limit=limit,
        query=query,
        offset=offset,
        trace_id=trace_id,
        include_linked=include_linked,
        include_entry_history=include_entry_history,
        topic=topic,
        role=role,
        skill=skill,
        tier=tier,
        bot_name=bot_name,
        status=status,
        routine_id=routine_id,
        routine_name=routine_name,
        routine_only=routine_only,
        identity=identity,
        tag=tag,
        trace_tag=trace_tag,
        on=on,
        from_=from_,
        to=to,
        created_on=created_on,
        created_from=created_from,
        created_to=created_to,
        updated_on=updated_on,
        updated_from=updated_from,
        updated_to=updated_to,
        sort_by=sort_by,
        sort_order=sort_order,
    )


def get_chat_sync(user_id: int, chat_id: str) -> Optional[Chat]:
    with get_db() as session:
        row = session.query(ChatEntity).filter_by(user_id=user_id, chat_id=chat_id).first()
        if not row:
            return None
        try:
            return _entity_to_chat(row)
        except Exception as e:
            logger.exception("Error parsing chat JSON: {}", e)
            return None


async def get_chat(user_id: int, chat_id: str) -> Optional[Chat]:
    return await asyncio.to_thread(get_chat_sync, user_id, chat_id)


def get_chat_row_version_sync(user_id: int, chat_id: str) -> Optional[tuple]:
    """Row version metadata without touching `json_content` (todo 5116).

    Returns `(updated_at, updated_at_unix, xmin)` for the snapshot cache's
    freshness check; `xmin` changes on any row write even when the timestamp
    precision repeats.
    """
    with get_db() as session:
        row = session.execute(
            text(
                "SELECT updated_at, updated_at_unix, xmin::text FROM chat "
                "WHERE user_id = :user_id AND chat_id = :chat_id"
            ),
            {"user_id": user_id, "chat_id": chat_id},
        ).first()
        if row is None:
            return None
        return (row[0], row[1], row[2])


async def get_chat_row_version(user_id: int, chat_id: str) -> Optional[tuple]:
    return await asyncio.to_thread(get_chat_row_version_sync, user_id, chat_id)


def count_chats_with_execution_target(user_id: int, target_name: str) -> int:
    """Chats pinned to an execution node, for the vm_config delete guard."""
    with get_db() as session:
        return session.query(ChatEntity.id).filter_by(
            user_id=user_id, execution_target=target_name,
        ).count()


def count_running_chats_for_node(user_id: int, target_name: str = "default") -> int:
    """Running chats that target one node; NULL/empty/ec2 mean the default node."""
    from sqlalchemy import or_

    canonical = target_name if target_name not in (None, "", "ec2") else "default"
    with get_db() as session:
        query = session.query(ChatEntity.id).filter_by(user_id=user_id, status="running")
        if canonical == "default":
            query = query.filter(or_(
                ChatEntity.execution_target.is_(None),
                ChatEntity.execution_target.in_(("", "default", "ec2")),
            ))
        else:
            query = query.filter(ChatEntity.execution_target == canonical)
        return query.count()


def chat_id_exists(user_id: int, chat_id: str) -> bool:
    """Return True if (user_id, chat_id) already has a row."""
    with get_db() as session:
        return (
            session.query(ChatEntity.id)
            .filter_by(user_id=user_id, chat_id=chat_id)
            .first()
            is not None
        )


def chat_exists(user_id: int, chat_id: str) -> bool:
    """Owner-scoped existence check for gateway reply routing."""
    return chat_id_exists(user_id, chat_id)


def _chat_status(chat: Chat) -> str:
    if chat.running:
        return "running"
    if chat.interrupted:
        return "interrupted"
    return "idle"


def _insert_chat_sync(user_id: int, chat: Chat, *, session=None) -> Chat:
    """Insert a new chat row. Never updates an existing row.

    Raises ChatIdCollision on a pre-check hit or on the DB unique constraint
    (IntegrityError), so a collision cannot silently overwrite another chat.
    """
    from storage.util import get_utc_iso8601_timestamp

    if not chat.id:
        raise ValueError("chat.id is required for insert")
    if chat_id_exists(user_id, chat.id):
        raise ChatIdCollision(user_id, chat.id)

    chat.update_time = get_utc_iso8601_timestamp()
    chat.topic = chat.role
    content = json.dumps(chat.to_dict())
    title = _extract_title(chat)
    search_text = _extract_search_text(chat)
    status = _chat_status(chat)
    entity = ChatEntity(
        user_id=user_id,
        chat_id=chat.id,
        title=title,
        external_id=chat.external_id,
        backend=chat.backend,
        backend_version=chat.backend_version,
        backend_version_launched=chat.backend_version_launched,
        bot_name=chat.bot_name,
        origin=chat.origin,
        tier=chat.tier,
        origin_chat_id=chat.origin_chat_id,
        role=chat.role,
        topic=chat.role,
        manager_identity=chat.manager_identity,
        skill=chat.skill,
        trace_id=chat.trace_id,
        routine_id=chat.routine_id,
        execution_target=chat.execution_target,
        provider_route=chat.provider_route,
        inline_action=chat.inline_action,
        json_content=content,
        search_text=search_text,
        status=status,
    )
    try:
        with (nullcontext(session) if session is not None else get_db()) as session:
            from storage.repository.todo import lock_todo
            if chat.trace_id and chat.role != ROOT_ROLE:
                lock_todo(session, user_id, chat.trace_id)
            session.add(entity)
            session.flush()
            for message in chat.messages:
                _index_voice_message(session, user_id, chat.id, message)
    except IntegrityError as exc:
        raise ChatIdCollision(user_id, chat.id) from exc
    return chat


async def insert_chat(user_id: int, chat: Chat) -> Chat:
    return await asyncio.to_thread(_insert_chat_sync, user_id, chat)


async def add_chat(user_id: int, chat: Chat) -> Chat:
    """Create a chat. Insert-only — collisions raise ChatIdCollision."""
    return await insert_chat(user_id, chat)


async def update_chat(user_id: int, chat: Chat) -> Chat:
    existing = await get_chat(user_id, chat.id)
    if not existing:
        raise ValueError(f"Chat with id {chat.id} not found")
    return await save_chat(user_id, chat)


def _delete_chat_sync(user_id: int, chat_id: str) -> bool:
    with get_db() as session:
        count = session.query(ChatEntity).filter_by(user_id=user_id, chat_id=chat_id).delete()
        return count > 0


async def delete_chat(user_id: int, chat_id: str) -> bool:
    return await asyncio.to_thread(_delete_chat_sync, user_id, chat_id)


def get_chat_meta(user_id: int, chat_id: str) -> Optional[tuple]:
    """Return (chat_id, title) for tag hydration, or None if missing."""
    metas = get_chat_metas(user_id, [chat_id])
    if chat_id not in metas:
        return None
    return (chat_id, metas[chat_id])


def get_chat_metas(user_id: int, chat_ids: List[str]) -> dict:
    """Return {chat_id: title} for owner-scoped tag hydration."""
    if not chat_ids:
        return {}
    with get_db() as session:
        rows = (
            session.query(ChatEntity.chat_id, ChatEntity.title, ChatEntity.enc_version)
            .filter(
                ChatEntity.user_id == user_id,
                ChatEntity.chat_id.in_(chat_ids),
            )
            .all()
        )
        from storage.crypto.orm import open_projected
        return {
            row.chat_id: (open_projected(
                session, user_id=user_id, table="chat", column="title", public_id=row.chat_id,
                enc_version=row.enc_version, value=row.title,
            ) or "")
            for row in rows
        }


def find_tag_rows_by_ids(user_id: int, chat_ids: List[str]) -> Dict[str, Dict]:
    """Column-projected tag hydration (v65): chat sidebar row fields."""
    if not chat_ids:
        return {}
    from storage.crypto.orm import open_projected
    from storage.entity.routine import RoutineEntity

    with get_db() as session:
        rows = (
            session.query(
                ChatEntity.chat_id,
                ChatEntity.title,
                ChatEntity.enc_version,
                ChatEntity.role,
                ChatEntity.topic,
                ChatEntity.skill,
                ChatEntity.bot_name,
                ChatEntity.trace_id,
                ChatEntity.routine_id,
                ChatEntity.backend,
                ChatEntity.execution_target,
                ChatEntity.origin,
                ChatEntity.status,
                ChatEntity.needs_attention,
                ChatEntity.created_at,
                ChatEntity.updated_at,
            )
            .filter(ChatEntity.user_id == user_id, ChatEntity.chat_id.in_(chat_ids))
            .all()
        )
        routine_ids = sorted({row.routine_id for row in rows if row.routine_id})
        routine_names: Dict[str, str] = {}
        if routine_ids:
            routine_names = {
                routine_id: open_projected(
                    session, user_id=user_id, table="routine", column="name", public_id=routine_id,
                    enc_version=enc_version, value=name,
                ) or ""
                for routine_id, name, enc_version in session.query(
                    RoutineEntity.routine_id, RoutineEntity.name, RoutineEntity.enc_version,
                ).filter(
                    RoutineEntity.user_id == user_id,
                    RoutineEntity.routine_id.in_(routine_ids),
                ).all()
            }
        hydrated: Dict[str, Dict] = {}
        for row in rows:
            hydrated[row.chat_id] = {
                "id": row.chat_id,
                "title": open_projected(
                    session, user_id=user_id, table="chat", column="title",
                    public_id=row.chat_id, enc_version=row.enc_version, value=row.title,
                ) or "",
                "role": effective_role(row.role, row.topic) or "",
                "skill": row.skill or "",
                "bot_name": row.bot_name or "",
                "trace_id": row.trace_id or "",
                "routine_id": row.routine_id or "",
                "routine_name": routine_names.get(row.routine_id or "", ""),
                "backend": row.backend or "",
                "execution_target": row.execution_target or "",
                "origin": row.origin or "",
                "status": row.status or "idle",
                "needs_attention": bool(row.needs_attention),
                "created_at": row.created_at or "",
                "updated_at": row.updated_at or "",
            }
        return hydrated


def _extract_content_text(content) -> str:
    """Extract plain text from message content (str or list of ContentPart)."""
    if isinstance(content, str):
        return content
    if content:
        return " ".join(part.text for part in content if hasattr(part, 'text') and part.text)
    return ""


def _extract_title(chat: Chat) -> str:
    for m in chat.messages:
        if m.role == 'user':
            text = _extract_content_text(m.content)
            return text[:100] if text else ""
    # Fallback to first assistant message if no user message found
    for m in chat.messages:
        if m.role == 'assistant':
            text = _extract_content_text(m.content).strip()
            if text:
                return text[:100]
    return ""


def _extract_search_text(chat: Chat) -> str:
    """Extract searchable text from chat messages (user + assistant text only)."""
    parts = []
    for m in chat.messages:
        if m.role in ('user', 'assistant'):
            text = _extract_content_text(m.content).strip()
            if text:
                parts.append(text)
    return "\n".join(parts)


def _resolve_immutable_field(entity: ChatEntity, chat: Chat, field: str):
    """Return the value to write for an immutable-once-set field.

    Rules:
    - entity value is None → take the DTO value (first-time assignment).
    - entity value is set and DTO matches (or is None) → keep entity value.
    - entity value is set and DTO differs → log warning and keep entity value.
    """
    entity_val = getattr(entity, field)
    chat_val = getattr(chat, field)
    # NULL is authoritative for roles: a released manager must stay released.
    # Roles are assigned on insertion and cleared by release_role, never by saves or acceptance.
    if field == "role":
        return entity_val
    if entity_val is None:
        return chat_val
    if chat_val is None or chat_val == entity_val:
        return entity_val
    logger.warning(
        "Refusing to mutate immutable chat field {}: chat_id={} existing={} attempted={}",
        field, chat.id, entity_val, chat_val,
    )
    return entity_val


def _resolve_routing_field(entity: ChatEntity, chat: Chat, field: str):
    """Return the value to write for a re-bottable routing field.

    bot_name and tier follow the bot a chat actually ran on, so a bot change
    accepted by the worker is persisted instead of being refused. An unset DTO
    value still never clears a persisted one: callers that never touched the
    field must not blank it.
    """
    chat_val = getattr(chat, field)
    return chat_val if chat_val else getattr(entity, field)


def _save_chat_sync(user_id: int, chat: Chat) -> Chat:
    from storage.util import get_utc_iso8601_timestamp
    chat.update_time = get_utc_iso8601_timestamp()

    with get_db() as session:
        entity = session.query(ChatEntity).filter_by(user_id=user_id, chat_id=chat.id).first()
        content = json.dumps(chat.to_dict())
        title = _extract_title(chat)
        search_text = _extract_search_text(chat)
        # Derive status from DTO
        if chat.running:
            status = "running"
        elif chat.interrupted:
            status = "interrupted"
        else:
            status = "idle"
        if entity:
            entity.json_content = content
            entity.title = title
            entity.search_text = search_text
            entity.origin_chat_id = chat.origin_chat_id
            entity.external_id = chat.external_id
            entity.backend = _resolve_immutable_field(entity, chat, "backend")
            entity.backend_version = _resolve_immutable_field(entity, chat, "backend_version")
            entity.backend_version_launched = _resolve_immutable_field(
                entity, chat, "backend_version_launched",
            )
            entity.bot_name = _resolve_routing_field(entity, chat, "bot_name")
            entity.origin = _resolve_immutable_field(entity, chat, "origin")
            entity.tier = _resolve_routing_field(entity, chat, "tier")
            entity.manager_identity = _resolve_immutable_field(entity, chat, "manager_identity")
            entity.skill = _resolve_immutable_field(entity, chat, "skill")
            entity.trace_id = _resolve_immutable_field(entity, chat, "trace_id")
            entity.routine_id = _resolve_immutable_field(entity, chat, "routine_id")
            entity.execution_target = _resolve_immutable_field(entity, chat, "execution_target")
            entity.provider_route = _resolve_routing_field(entity, chat, "provider_route")
            entity.inline_action = _resolve_immutable_field(entity, chat, "inline_action")
            entity.status = status
        else:
            chat.topic = chat.role
            content = json.dumps(chat.to_dict())
            entity = ChatEntity(
                user_id=user_id,
                chat_id=chat.id,
                title=title,
                external_id=chat.external_id,
                backend=chat.backend,
                backend_version=chat.backend_version,
                backend_version_launched=chat.backend_version_launched,
                bot_name=chat.bot_name,
                origin=chat.origin,
                tier=chat.tier,
                origin_chat_id=chat.origin_chat_id,
                role=chat.role,
                topic=chat.role,
                manager_identity=chat.manager_identity,
                skill=chat.skill,
                trace_id=chat.trace_id,
                routine_id=chat.routine_id,
                execution_target=chat.execution_target,
                provider_route=chat.provider_route,
                inline_action=chat.inline_action,
                json_content=content,
                search_text=search_text,
                status=status,
            )
            session.add(entity)
        return chat


class EffortOnRunningChat(Exception):
    """Explicit effort cannot join a run that has already started."""


def _index_voice_message(session, user_id: int, chat_id: str, message) -> None:
    """Record one take -> message row per take (todo 4489).

    A redelivered voice note can present the same take twice; the first link
    wins, so the unique (user_id, take_id) conflict is swallowed inside a
    per-take savepoint instead of failing acceptance.
    """
    from storage.service.chat import voice_link_payloads

    for link in voice_link_payloads(message):
        try:
            with session.begin_nested():
                session.add(ChatVoiceMessageEntity(user_id=user_id, chat_id=chat_id, **link))
        except IntegrityError:
            logger.info("Voice take {} is already linked; keeping the first message", link["take_id"])


def accept_or_start_chat(user_id: int, chat_id: str, *, message=None,
                         human_reply=False, trace_id=None, role=None, skill=None,
                         event_id=None, session=None,
                         current_limit=None, pending_limit=None, decision_time=None):
    """Lock todo before chat; append/start and conditional resume commit together.

    Explicit non-root trace conflicts fail before mutation (todo 3458), replacing
    the legacy warn-and-run behavior. Root queue traces never bind or resume a
    todo; preserve any legacy persisted root metadata rather than repairing it.

    `event_id` marks an append that a durable server-side event may retry
    (todo 3493): the message is appended at most once for that event, so a
    delivery retried after a crash or a lost response cannot duplicate it.

    `human_reply` is the accepted human-message provenance (web send, `y chat -i`,
    authenticated Telegram input): an accepted human reply in a bound trace chat
    auto-resumes an awaiting todo to active in this same transaction. A callback,
    dispatch or worker run-entry (`human_reply=False`) never resumes.
    A supplied session makes acceptance part of the durable sender's transaction.
    """
    from storage.repository.todo import lock_todo
    from storage.service.todo import clear_machine_wait_locked, resume_locked
    from storage.util import get_utc_iso8601_timestamp

    with (nullcontext(session) if session is not None else get_db()) as session:
        identity = session.query(
            ChatEntity.trace_id, ChatEntity.role, ChatEntity.topic, ChatEntity.origin,
        ).filter_by(user_id=user_id, chat_id=chat_id).first()
        if identity is None:
            raise ValueError("Chat not found")
        if identity.origin is not None:
            from storage.service.resume_gate import IMPORTED_ORIGINS, imported_archive_refusal
            if identity.origin in IMPORTED_ORIGINS:
                raise imported_archive_refusal()
        if trace_id and identity.trace_id and trace_id != identity.trace_id and effective_role(identity.role, identity.topic) != ROOT_ROLE:
            raise ValueError("Chat trace_id mismatch")
        # Roles are create-time identity. A queued stale manager launch must
        # not reclaim a singleton role that has since been released.
        resolved_role = effective_role(identity.role, identity.topic)
        effective_trace = identity.trace_id or (trace_id if resolved_role != ROOT_ROLE else None)
        todo = (lock_todo(session, user_id, effective_trace)
                if effective_trace and resolved_role != ROOT_ROLE else None)
        row = (session.query(ChatEntity).filter_by(user_id=user_id, chat_id=chat_id)
               .populate_existing().with_for_update().first())
        if row is None or (row.trace_id, row.role, row.topic, row.origin) != (
            identity.trace_id, identity.role, identity.topic, identity.origin
        ):
            raise ValueError("Chat identity changed during acceptance")
        chat = _entity_to_chat(row)
        already_running = chat.running
        if message is not None and event_id is not None and any(
                existing.id == message.id for existing in chat.messages):
            # A durable event retry whose message is already persisted is a
            # no-op: it must not reserve a fresh run or flip an idle chat back
            # to running after the original run finished (todo 5117 review).
            return chat, already_running
        if message is not None and not already_running and (
            current_limit is not None or pending_limit is not None
        ):
            # Only a cold restore of the next turn is gated; a running turn is
            # mid-conversation and the handoff reminder is independent of this.
            from storage.service.resume_gate import (
                ChatReadOnly, age_exceeds_window, decision_clock, pick_limit, resolve_measurement,
            )

            clock = decision_clock(decision_time)
            evidence = resolve_measurement(
                user_id, chat, session=session, limit_applicable=True, now=clock,
            )
            gate_limit = pick_limit(current_limit, pending_limit, evidence.tokens)
            if (gate_limit is not None and evidence.tokens is not None
                    and evidence.tokens >= gate_limit
                    and age_exceeds_window(evidence.requested_at, clock)):
                raise ChatReadOnly(evidence.tokens, gate_limit)
        if message is not None and message.reasoning_effort and already_running:
            raise EffortOnRunningChat("effort applies per launch; resend after the run ends")
        if message is not None:
            chat.messages.append(message)
            _index_voice_message(session, user_id, chat_id, message)
        chat.trace_id = effective_trace
        chat.role = resolved_role
        chat.skill = chat.skill or skill or (resolved_role if resolved_role != ROOT_ROLE else None)
        if message is not None and not already_running:
            # Idle acceptance is what reserves the next run, and it owns exactly
            # one queue send for it. A send into a busy chat reserves nothing:
            # the live run's closeout sees the message and keeps the chat busy.
            chat.run_seq = (chat.run_seq or 0) + 1
        chat.running = True
        if message is not None:
            chat.interrupted = False
        chat.update_time = get_utc_iso8601_timestamp()
        row.trace_id = effective_trace
        row.skill = chat.skill
        row.status = "running"
        row.json_content = json.dumps(chat.to_dict())
        row.title = _extract_title(chat)
        row.search_text = _extract_search_text(chat)
        if (message is not None and todo is not None
                and todo.machine_wait and todo.machine_wait.get("chat_id") == chat_id):
            clear_machine_wait_locked(session, todo)
        if human_reply and todo is not None and todo.status == "awaiting":
            resume_locked(session, todo)
        session.flush()
        return chat, already_running


def _trailing_user_run_start(chat: Chat):
    """Index of the first message in the chat's trailing run of user messages."""
    start = None
    for index in range(len(chat.messages) - 1, -1, -1):
        if chat.messages[index].role != "user":
            break
        start = index
    return start


def pending_run_inputs(chat: Chat, handled_ids, scope_first_id, scope_trailing=False) -> list:
    """User message ids belonging to this run that it did not answer.

    Scoped by position, not by being at the tail: the incident shape is
    `initial user, late user, old assistant`, where the unanswered message is
    followed by output, so a trailing-suffix scan reports nothing to recover.
    `scope_first_id` is the run's own first input; everything user-role from
    there on is either handled or still owed.

    `scope_trailing` is limited to pre-upgrade process records with no input
    anchor. New runs never infer handled input from transcript tail shape.
    """
    if scope_trailing:
        start = _trailing_user_run_start(chat)
    elif scope_first_id:
        start = next((i for i, m in enumerate(chat.messages) if m.id == scope_first_id), None)
    else:
        start = None
    if start is None:
        return []
    handled = set(handled_ids or ())
    return [m.id for m in chat.messages[start:]
            if m.role == "user" and m.id and m.id not in handled]


def close_out_chat_run(user_id: int, chat_id: str, *, trace_id=None, handled_ids=None,
                       scope_first_id=None, scope_trailing=False,
                       continuation_allowed=True, apply_metadata=None, expected_run_seq=None,
                       closeout_id=None, resume_5xx_retries=0, post_hooks=None):
    """The single busy-to-idle decision for a finished run.

    Shares acceptance's lock ordering (todo before chat) so the two transitions
    serialize: a message accepted before this runs is visible here and keeps the
    chat busy under a freshly reserved run the caller must launch; a message
    accepted after finds the chat idle and owns its own queue send. Completion
    metadata is applied inside the same transaction, so no stale whole-chat
    snapshot follows the transition.

    Returns `(chat, pending_ids, run_seq)`; `(None, [], None)` when the chat is
    gone or is no longer this run's to close.
    """
    from storage.repository.todo import lock_todo
    from storage.util import get_utc_iso8601_timestamp

    with get_db() as session:
        lock_todo(session, user_id, trace_id)
        row = (session.query(ChatEntity).filter_by(user_id=user_id, chat_id=chat_id)
               .populate_existing().with_for_update().first())
        if row is None or (effective_role(row.role, row.topic) != ROOT_ROLE and row.trace_id != trace_id):
            return None, [], None
        chat = _entity_to_chat(row)
        receipt = chat.closeout_receipt or {}
        if closeout_id and receipt.get("id") == closeout_id:
            return chat, receipt["pending_ids"], receipt["run_seq"]
        if expected_run_seq is not None and chat.run_seq != expected_run_seq:
            return None, [], None
        if apply_metadata is not None:
            apply_metadata(chat)
        pending = ([] if chat.interrupted or not continuation_allowed
                   else pending_run_inputs(chat, handled_ids, scope_first_id, scope_trailing))
        if pending:
            chat.running = True
            chat.run_seq = (chat.run_seq or 0) + 1
        else:
            chat.running = False
        if closeout_id:
            chat.closeout_receipt = {
                "id": closeout_id, "pending_ids": pending, "run_seq": chat.run_seq,
                "handled_ids": list(handled_ids or ()),
                "resume_5xx_retries": resume_5xx_retries, "post_hooks": post_hooks,
            }
        chat.update_time = get_utc_iso8601_timestamp()
        _write_chat_to_row(row, chat)
        session.flush()
        return chat, pending, chat.run_seq


async def save_chat(user_id: int, chat: Chat) -> Chat:
    return await asyncio.to_thread(_save_chat_sync, user_id, chat)


def _get_chat_by_id_sync(chat_id: str) -> Optional[Chat]:
    """Fetch chat by ID without user_id filter (for worker use). Sync."""
    with get_db() as session:
        row = session.query(ChatEntity).filter_by(chat_id=chat_id).first()
        if not row:
            return None
        try:
            return _entity_to_chat(row)
        except Exception as e:
            logger.exception("Error parsing chat JSON: {}", e)
            return None


def _write_chat_to_row(entity: ChatEntity, chat: Chat) -> None:
    """Persist a DTO onto an already-loaded row. The single row-write rule.

    Promoted columns are written here and nowhere else, so any path that mutates
    a chat (snapshot save or locked mutation) keeps the blob and the columns in
    step.
    """
    entity.json_content = json.dumps(chat.to_dict())
    entity.title = _extract_title(chat)
    entity.search_text = _extract_search_text(chat)
    entity.origin_chat_id = chat.origin_chat_id
    entity.external_id = chat.external_id
    entity.backend = _resolve_immutable_field(entity, chat, "backend")
    entity.backend_version = _resolve_immutable_field(entity, chat, "backend_version")
    entity.backend_version_launched = _resolve_immutable_field(
        entity, chat, "backend_version_launched",
    )
    entity.bot_name = _resolve_routing_field(entity, chat, "bot_name")
    entity.origin = _resolve_immutable_field(entity, chat, "origin")
    entity.tier = _resolve_routing_field(entity, chat, "tier")
    entity.manager_identity = _resolve_immutable_field(entity, chat, "manager_identity")
    entity.skill = _resolve_immutable_field(entity, chat, "skill")
    entity.trace_id = _resolve_immutable_field(entity, chat, "trace_id")
    entity.routine_id = _resolve_immutable_field(entity, chat, "routine_id")
    entity.execution_target = _resolve_immutable_field(entity, chat, "execution_target")
    entity.provider_route = _resolve_routing_field(entity, chat, "provider_route")
    entity.inline_action = _resolve_immutable_field(entity, chat, "inline_action")
    entity.status = _chat_status(chat)


def _save_chat_by_id_sync(chat: Chat) -> Chat:
    """Save chat without user_id filter (for worker use). Sync.

    Writes back a whole snapshot, so it must not be used on a path where a
    message may have been accepted since the snapshot was read; use
    `mutate_chat_locked` there instead.
    """
    from storage.util import get_utc_iso8601_timestamp
    chat.update_time = get_utc_iso8601_timestamp()

    with get_db() as session:
        entity = session.query(ChatEntity).filter_by(chat_id=chat.id).first()
        if not entity:
            raise ValueError(f"Chat with id {chat.id} not found")
        _write_chat_to_row(entity, chat)
        return chat


def mutate_chat_locked(chat_id: str, mutate, *, user_id: int = None, touch: bool = True):
    """Apply `mutate(chat)` to the current row under its own row lock.

    The runtime append/patch counterpart to `_save_chat_by_id_sync`: the chat is
    read inside the lock that acceptance also takes, so a user message accepted
    concurrently is either already visible to `mutate` or lands after this
    write, and can never be erased by a stale snapshot. `touch=False` preserves
    the row timestamps for historical-row write-backs (entry delivery updates).

    Returns `(chat, mutate_result)`, or `(None, None)` when the chat is gone.
    """
    from storage.util import get_utc_iso8601_timestamp

    with get_db() as session:
        query = session.query(ChatEntity).filter_by(chat_id=chat_id)
        if user_id is not None:
            query = query.filter_by(user_id=user_id)
        row = query.populate_existing().with_for_update().first()
        if row is None:
            return None, None
        original_updated_at = row.updated_at
        original_updated_at_unix = row.updated_at_unix
        chat = _entity_to_chat(row)
        original_update_time = chat.update_time
        outcome = mutate(chat)
        if touch:
            chat.update_time = get_utc_iso8601_timestamp()
        else:
            chat.update_time = original_update_time
        _write_chat_to_row(row, chat)
        if not touch:
            row.updated_at = original_updated_at
            row.updated_at_unix = original_updated_at_unix
            flag_modified(row, "updated_at")
            flag_modified(row, "updated_at_unix")
        session.flush()
        return chat, outcome


# A redelivered SQS message may recover a claimed run only after the claim age
# exceeds this bound; the worker heartbeat keeps a live delivery invisible, so a
# redelivery after this window is an abandoned pre-launch delivery (todo 5105).
RUN_CLAIM_RECOVERY_SECONDS = 90


def claim_chat_run_status(
    user_id: int,
    chat_id: str,
    run_seq: int = None,
    stale_after_seconds: float = RUN_CLAIM_RECOVERY_SECONDS,
) -> Tuple[str, int]:
    """Attempt to enter a reserved run and report a duplicate's disposition.

    Returns ``(status, expected_seq)``:
      - ``claimed``: this delivery now owns the reservation.
      - ``in_progress``: the same sequence was claimed recently; a duplicate
        delivery must leave the message for redelivery.
      - ``stale_claim``: the same sequence was claimed before the recovery
        window; the worker may reclaim it when no process was registered.
      - ``stale``: the chat is idle/interrupted or the reservation moved on.
    """
    now = time.time()

    def mutate(chat):
        expected = run_seq
        if not expected:
            # Fresh-chat queue producers historically have no reservation.
            # Only the first such entry can bootstrap it; later unversioned
            # deliveries must not claim a reserved successor.
            if chat.run_seq:
                return "stale", chat.run_seq
            expected = 1
            chat.run_seq = expected
        if chat.interrupted:
            if chat.running:
                chat.running = False
            return "stale", expected
        if not chat.running or chat.run_seq != expected:
            return "stale", expected
        claimed_seq = chat.run_claimed_seq or 0
        if claimed_seq > expected:
            return "stale", expected
        if claimed_seq == expected:
            claimed_at = float(chat.run_claimed_at or 0)
            if claimed_at and now - claimed_at < stale_after_seconds:
                return "in_progress", expected
            return "stale_claim", expected
        chat.run_claimed_seq = expected
        chat.run_claimed_at = now
        return "claimed", expected

    _chat, outcome = mutate_chat_locked(chat_id, mutate, user_id=user_id)
    if outcome is None:
        return "stale", run_seq or 0
    return outcome


def claim_chat_run(user_id: int, chat_id: str, run_seq: int = None) -> bool:
    """Claim a reserved run sequence for this worker entry (boolean wrapper)."""
    status, _expected = claim_chat_run_status(user_id, chat_id, run_seq)
    return status == "claimed"


def reclaim_chat_run(
    user_id: int,
    chat_id: str,
    run_seq: int,
    stale_after_seconds: float = RUN_CLAIM_RECOVERY_SECONDS,
) -> bool:
    """Take over a stale claim after the worker confirmed no process registered.

    The timestamp update serializes concurrent recovery attempts: only one
    redelivery wins the reclaim, and another attempt is deferred.
    """
    now = time.time()

    def mutate(chat):
        if (not chat.running or chat.interrupted or chat.run_seq != run_seq
                or (chat.run_claimed_seq or 0) != run_seq):
            return False
        claimed_at = float(chat.run_claimed_at or 0)
        if claimed_at and now - claimed_at < stale_after_seconds:
            return False
        chat.run_claimed_at = now
        return True

    _chat, reclaimed = mutate_chat_locked(chat_id, mutate, user_id=user_id)
    return bool(reclaimed)


async def get_chat_by_id(chat_id: str) -> Optional[Chat]:
    return await asyncio.to_thread(_get_chat_by_id_sync, chat_id)


def find_external_id_map(user_id: int, backend: str) -> Dict[str, tuple]:
    """Return {external_id: (chat_id, updated_at_unix)} for all chats with the given backend."""
    with get_db() as session:
        rows = (session.query(ChatEntity.external_id, ChatEntity.chat_id, ChatEntity.updated_at_unix)
                .filter_by(user_id=user_id, backend=backend)
                .filter(ChatEntity.external_id.isnot(None))
                .all())
        return {r.external_id: (r.chat_id, r.updated_at_unix) for r in rows}


def _find_chat_by_origin_sync(user_id: int, origin_chat_id: str) -> List[Chat]:
    with get_db() as session:
        rows = (session.query(ChatEntity)
                .filter_by(user_id=user_id, origin_chat_id=origin_chat_id)
                .all())
        result = []
        for row in rows:
            try:
                result.append(_entity_to_chat(row))
            except Exception:
                pass
        return result


async def find_chat_by_origin(user_id: int, origin_chat_id: str) -> List[Chat]:
    """Find chats by origin_chat_id column (for share dedup)."""
    return await asyncio.to_thread(_find_chat_by_origin_sync, user_id, origin_chat_id)


async def save_chat_by_id(chat: Chat) -> Chat:
    return await asyncio.to_thread(_save_chat_by_id_sync, chat)


def find_running_chats_older_than(cutoff_unix: int, *, after_id: int = 0,
                                  limit: int = 100) -> List[Tuple[int, int, str]]:
    """Keyset page of (id, user_id, chat_id) still marked running before cutoff_unix (ms)."""
    with get_db() as session:
        rows = (session.query(ChatEntity.id, ChatEntity.user_id, ChatEntity.chat_id)
                .filter(ChatEntity.status == "running")
                .filter(ChatEntity.updated_at_unix < cutoff_unix)
                .filter(ChatEntity.id > after_id)
                .order_by(ChatEntity.id.asc())
                .limit(limit)
                .all())
        return [(row.id, row.user_id, row.chat_id) for row in rows]


def stop_orphan_running_chat(user_id: int, chat_id: str, cutoff_unix: int, is_live) -> bool:
    """Clear running for one owner's chat only while it is still running and still older than cutoff.

    Locks the trace's todo before the chat row (same order as accept/start and
    terminal persistence) so a concurrent start cannot be overwritten. A stale
    scan is not proof of an orphan: `is_live(chat_id)` must be a fresh,
    owner-matched, consistent process lookup and is evaluated inside the lock;
    if it reports a live process or raises, the row stays running.
    """
    from storage.repository.todo import lock_todo
    from storage.util import get_utc_iso8601_timestamp

    with get_db() as session:
        identity = session.query(ChatEntity.trace_id, ChatEntity.role, ChatEntity.topic).filter_by(
            user_id=user_id, chat_id=chat_id).first()
        if identity is None:
            return False
        if identity.trace_id and effective_role(identity.role, identity.topic) != ROOT_ROLE:
            lock_todo(session, user_id, identity.trace_id)
        row = (session.query(ChatEntity).filter_by(user_id=user_id, chat_id=chat_id)
               .populate_existing().with_for_update().first())
        if row is None or row.status != "running" or (row.updated_at_unix or 0) >= cutoff_unix:
            return False
        if is_live(chat_id):
            return False
        chat = _entity_to_chat(row)
        chat.running = False
        chat.update_time = get_utc_iso8601_timestamp()
        row.json_content = json.dumps(chat.to_dict())
        row.status = _chat_status(chat)
        return True


def list_trace_ids(user_id: int, limit: int = 50, offset: int = 0, trace_id: str = None) -> list:
    """List distinct trace_ids, ordered by most recently updated."""
    with get_db() as session:
        q = (session.query(
                ChatEntity.trace_id,
                func.max(ChatEntity.updated_at).label("updated_at"),
             )
             .filter_by(user_id=user_id)
             .filter(ChatEntity.trace_id.isnot(None)))
        if trace_id:
            q = q.filter(ChatEntity.trace_id.contains(trace_id))
        rows = (q.group_by(ChatEntity.trace_id)
                 .order_by(func.max(ChatEntity.updated_at_unix).desc())
                 .offset(offset)
                 .limit(limit)
                 .all())
        return [
            {"trace_id": row.trace_id, "updated_at": row.updated_at or ""}
            for row in rows
        ]


def release_role(user_id: int, role: str, except_chat_id: Optional[str] = None, *,
                 identity: str = DEFAULT_MANAGER_IDENTITY, session=None) -> int:
    """Release active root managers of one identity (todo 4959).

    Defaults to the default identity so existing callers never release a
    tag Manager's active session. Released rows keep `manager_identity`.
    """
    if role != ROOT_ROLE:
        raise ValueError("Only the manager role is singleton")
    identity = identity or DEFAULT_MANAGER_IDENTITY
    with (nullcontext(session) if session is not None else get_db()) as session:
        q = session.query(ChatEntity).filter(
            ChatEntity.user_id == user_id, effective_role_expr(role),
            _active_manager_identity_clause(identity))
        if except_chat_id:
            q = q.filter(ChatEntity.chat_id != except_chat_id)
        return q.update({"role": None, "topic": case(
            (ChatEntity.topic == ROOT_ROLE, "manager-archived"),
            else_=ChatEntity.topic,
        )}, synchronize_session=False)


def rename_bot_name(user_id: int, old_name: str, new_name: str) -> int:
    """Rename `bot_name` from `old_name` to `new_name` on all chats matching
    (user_id, bot_name). Returns the affected row count.

    Direct UPDATE so the rename lands on every row in one statement without
    loading and re-saving each chat. Unlike `release_role` above, this does not
    protect the new name: `bot_name` is a routing field (`_resolve_routing_field`),
    so an in-flight worker holding a stale DTO can write the old name back on its
    next save, after which resolution for that one chat degrades to the tier2
    pool with a warning. Accepted: renames are rare, the window is the few
    hundred ms between a worker's chat load and its next save, and the blast
    radius is a single chat row that the next explicit `--bot` fixes.
    """
    with get_db() as session:
        return (session.query(ChatEntity)
                .filter_by(user_id=user_id, bot_name=old_name)
                .update({"bot_name": new_name}))


def find_phase_worker_row(
    user_id: int,
    trace_id: str,
    eligible: Callable[[Chat, Optional[str]], bool],
    *,
    limit: int,
    max_json_chars: int,
) -> Optional[PhaseWorkerRow]:
    """Return the first eligible row inside a bounded newest-first window.

    Each body SELECT enforces the remaining character budget against its current
    row version, and the actual returned length is accounted before hydration.
    Eligibility is checked before the next row is read. Exhausting either budget
    intentionally returns no candidate rather than delaying the dispatch.
    """
    if limit <= 0 or max_json_chars <= 0:
        return None
    with get_db() as session:
        metadata_rows = (session.query(
                    ChatEntity.id,
                    ChatEntity.chat_id,
                    ChatEntity.enc_version,
                    ChatEntity.topic,
                    ChatEntity.role,
                    ChatEntity.status,
                    ChatEntity.updated_at,
                    ChatEntity.updated_at_unix,
                    ChatEntity.external_id,
                    ChatEntity.trace_id,
                    ChatEntity.backend,
                    ChatEntity.backend_version,
                    ChatEntity.backend_version_launched,
                    ChatEntity.bot_name,
                    ChatEntity.tier,
                    ChatEntity.skill,
                    ChatEntity.routine_id,
                    ChatEntity.execution_target,
                    ChatEntity.provider_route,
                    func.length(ChatEntity.json_content).label("json_chars"),
                )
                .filter_by(user_id=user_id, trace_id=trace_id)
                .filter(ChatEntity.role.is_(None))
                .order_by(ChatEntity.updated_at_unix.desc(), ChatEntity.id.desc())
                .limit(limit)
                .all())
        hydrated_json_chars = 0
        for metadata in metadata_rows:
            json_chars = metadata.json_chars or 0
            if hydrated_json_chars + json_chars > max_json_chars:
                return None
            remaining_json_chars = max_json_chars - hydrated_json_chars
            body = (session.query(ChatEntity.json_content)
                    .filter_by(id=metadata.id)
                    .filter(func.length(ChatEntity.json_content) <= remaining_json_chars)
                    .first())
            if body is None:
                return None
            from storage.crypto.orm import open_projected
            json_content = open_projected(
                session, user_id=user_id, table="chat", column="json_content",
                public_id=metadata.chat_id, enc_version=metadata.enc_version, value=body.json_content,
            )
            actual_json_chars = len(json_content)
            if actual_json_chars > remaining_json_chars:
                return None
            row = ChatEntity(
                id=metadata.id,
                topic=metadata.topic,
                role=metadata.role,
                external_id=metadata.external_id,
                trace_id=metadata.trace_id,
                backend=metadata.backend,
                backend_version=metadata.backend_version,
                backend_version_launched=metadata.backend_version_launched,
                bot_name=metadata.bot_name,
                tier=metadata.tier,
                skill=metadata.skill,
                routine_id=metadata.routine_id,
                execution_target=metadata.execution_target,
                provider_route=metadata.provider_route,
                json_content=json_content,
            )
            chat = _entity_to_chat(row)
            hydrated_json_chars += actual_json_chars
            if eligible(chat, metadata.topic):
                return PhaseWorkerRow(
                    chat=chat,
                    topic=metadata.topic,
                    status=metadata.status or "idle",
                    updated_at=metadata.updated_at or "",
                    updated_at_unix=metadata.updated_at_unix or 0,
                )
        return None


def find_chat_by_role_and_trace(user_id: int, role: str, trace_id: str) -> Optional[Chat]:
    """Find a chat with the given role and trace_id."""
    with get_db() as session:
        row = (session.query(ChatEntity)
               .filter_by(user_id=user_id, trace_id=trace_id).filter(effective_role_expr(role))
               .order_by(ChatEntity.updated_at_unix.desc())
               .first())
        if row:
            try:
                return _entity_to_chat(row)
            except Exception:
                pass
        return None


def find_chat_by_role(user_id: int, role: str) -> Optional[Chat]:
    """Find the most recent chat with the given role (ignoring trace_id).

    The manager role resolves to the default Manager identity only.
    """
    with get_db() as session:
        q = session.query(ChatEntity).filter_by(user_id=user_id).filter(effective_role_expr(role))
        if role == ROOT_ROLE:
            q = q.filter(_active_manager_identity_clause(DEFAULT_MANAGER_IDENTITY))
        row = q.order_by(ChatEntity.updated_at.desc(), ChatEntity.chat_id.desc()).first()
        if row:
            try:
                return _entity_to_chat(row)
            except Exception:
                pass
        return None


def find_chats_by_role(user_id: int, role: str) -> List[Chat]:
    """All chats of one role, newest first (deterministic chat_id tiebreak)."""
    with get_db() as session:
        rows = (
            session.query(ChatEntity)
            .filter_by(user_id=user_id)
            .filter(effective_role_expr(role))
            .order_by(ChatEntity.updated_at.desc(), ChatEntity.chat_id.desc())
            .all()
        )
        result = []
        for row in rows:
            try:
                result.append(_entity_to_chat(row))
            except Exception:
                pass
        return result


def has_dev_chat(user_id: int, trace_id: str) -> bool:
    """Whether any chat on this trace was dispatched to the dev skill.

    The dev trace gate (todo 4677) keys on `skill`: the design / plan / impl /
    review phase chats of a dev trace carry it, so one query covers the whole
    trace (including the leader's own launches) and traces without a worktree.
    Query errors propagate; the caller keeps the feature off.
    """
    with get_db() as session:
        return (session.query(ChatEntity.id)
                .filter_by(user_id=user_id, trace_id=trace_id, skill="dev")
                .first()) is not None


def find_chats_with_messages_by_trace_id(user_id: int, trace_id: str) -> list:
    """Find all chats in a trace, returning (chat_id, title, topic, skill, backend, bot_name, json_content) tuples.
    Includes json_content so caller can extract message-level time segments."""
    with get_db() as session:
        rows = (session.query(ChatEntity)
                .filter_by(user_id=user_id, trace_id=trace_id)
                .order_by(ChatEntity.created_at_unix.asc())
                .all())
        return [
            (row.chat_id, row.title or "", row.topic or "", effective_role(row.role, row.topic) or "", row.skill or "", row.backend or "", row.bot_name or "", row.json_content)
            for row in rows
        ]


def find_chats_by_trace_id(user_id: int, trace_id: str) -> List[ChatSummary]:
    """Find all chats that participate in a given trace."""
    with get_db() as session:
        rows = (session.query(ChatEntity)
                .filter_by(user_id=user_id, trace_id=trace_id)
                .options(defer(ChatEntity.json_content))
                .order_by(ChatEntity.updated_at_unix.desc())
                .all())
        return [
            ChatSummary(
                chat_id=row.chat_id,
                title=row.title or "",
                created_at=row.created_at or "",
                updated_at=row.updated_at or "",
                topic=row.topic or "",
                role=effective_role(row.role, row.topic) or "",
                skill=row.skill or "",
                routine_id=row.routine_id or "",
                backend=row.backend or "",
                bot_name=row.bot_name or "",
                execution_target=row.execution_target or "",
                created_at_unix=row.created_at_unix or 0,
                updated_at_unix=row.updated_at_unix or 0,
                status=row.status or "idle",
                needs_attention=bool(row.needs_attention),
            )
            for row in rows
        ]


def find_latest_chat_by_role(user_id: int, role: Optional[str]) -> Optional[Chat]:
    """Find the most recent chat for a given role (or role IS NULL when role=None).

    The manager role resolves to the default Manager identity only; tag
    Managers are addressed by identity (todo 4959).
    """
    with get_db() as session:
        q = session.query(ChatEntity).filter_by(user_id=user_id)
        q = q.filter(effective_role_expr(role))
        if role == ROOT_ROLE:
            q = q.filter(_active_manager_identity_clause(DEFAULT_MANAGER_IDENTITY))
        row = q.order_by(ChatEntity.updated_at.desc(), ChatEntity.chat_id.desc()).first()
        if not row:
            return None
        try:
            return _entity_to_chat(row)
        except Exception as e:
            logger.exception("Error parsing chat JSON: {}", e)
            return None


def find_active_manager(user_id: int, identity: str) -> Optional[Chat]:
    """Find the active root Manager chat for one identity (todo 4959)."""
    identity = identity or DEFAULT_MANAGER_IDENTITY
    with get_db() as session:
        q = session.query(ChatEntity).filter_by(user_id=user_id).filter(
            effective_role_expr(ROOT_ROLE), _active_manager_identity_clause(identity))
        row = q.order_by(ChatEntity.updated_at_unix.desc()).first()
        if not row:
            return None
        try:
            return _entity_to_chat(row)
        except Exception as e:
            logger.exception("Error parsing chat JSON: {}", e)
            return None


def find_latest_chat_by_trace_id(user_id: int, trace_id: str) -> Optional[Chat]:
    """Find the most recent chat for a given trace_id."""
    with get_db() as session:
        row = (session.query(ChatEntity)
               .filter_by(user_id=user_id, trace_id=trace_id)
               .order_by(ChatEntity.updated_at_unix.desc())
               .first())
        if not row:
            return None
        try:
            return _entity_to_chat(row)
        except Exception as e:
            logger.exception("Error parsing chat JSON: {}", e)
            return None


def idle_attention_traces(session, user_ids: set, trace_ids: set) -> set:
    """Batch candidate hints; the fault claim rechecks attention under the todo lock."""
    if not user_ids or not trace_ids:
        return set()
    rows = (session.query(ChatEntity.user_id, ChatEntity.trace_id)
            .filter(ChatEntity.user_id.in_(user_ids), ChatEntity.trace_id.in_(trace_ids),
                    ChatEntity.status == "idle", ChatEntity.needs_attention.is_(True))
            .distinct().all())
    return {(row.user_id, row.trace_id) for row in rows}


def find_chat_states(user_id: int, chat_ids: list) -> dict:
    """Return ``{chat_id: (status, needs_attention)}``; missing chats are omitted."""
    if not chat_ids:
        return {}
    with get_db() as session:
        rows = (session.query(ChatEntity.chat_id, ChatEntity.status, ChatEntity.needs_attention)
                .filter_by(user_id=user_id)
                .filter(ChatEntity.chat_id.in_(chat_ids))
                .all())
        return {row.chat_id: (row.status or "idle", bool(row.needs_attention)) for row in rows}


def get_trace_chat_status(user_id: int, trace_ids: list) -> dict:
    """Return {trace_id: {"has_running": bool}} for given trace_ids."""
    from sqlalchemy import case
    if not trace_ids:
        return {}
    with get_db() as session:
        rows = (session.query(
                    ChatEntity.trace_id,
                    func.max(case((ChatEntity.status == "running", 1), else_=0)).label("has_running"),
                )
                .filter_by(user_id=user_id)
                .filter(ChatEntity.trace_id.in_(trace_ids))
                .group_by(ChatEntity.trace_id)
                .all())
        return {
            row.trace_id: {"has_running": bool(row.has_running)}
            for row in rows
        }


def trace_last_activity(user_id: int, trace_ids: List[str]) -> Dict[str, int]:
    """Return `{trace_id: max chat updated_at_unix}` for the given traces.

    Index-grouped by trace so the overview can merge chat activity into each
    todo's last-activity time without scanning all chats.
    """
    trace_ids = sorted({trace_id for trace_id in (trace_ids or []) if trace_id})
    if not trace_ids:
        return {}
    with get_db() as session:
        rows = (
            session.query(
                ChatEntity.trace_id,
                func.max(ChatEntity.updated_at_unix),
            )
            .filter(ChatEntity.user_id == user_id)
            .filter(ChatEntity.trace_id.in_(trace_ids))
            .group_by(ChatEntity.trace_id)
            .all()
        )
        return {
            trace_id: int(updated)
            for trace_id, updated in rows
            if trace_id and updated is not None
        }


def list_recent_chats(user_id: int, since_unix: int, limit: int) -> List[Dict]:
    """Return chats updated at or after `since_unix`, newest first.

    Only summary columns are selected; the chat JSON is never loaded.
    """
    if limit <= 0:
        return []
    with get_db() as session:
        rows = (
            session.query(
                ChatEntity.chat_id,
                ChatEntity.trace_id,
                ChatEntity.updated_at_unix,
                ChatEntity.status,
            )
            .filter(ChatEntity.user_id == user_id)
            .filter(ChatEntity.updated_at_unix >= since_unix)
            .order_by(ChatEntity.updated_at_unix.desc())
            .limit(limit)
            .all()
        )
        return [
            {
                "chat_id": chat_id,
                "trace_id": trace_id,
                "updated_at_unix": int(updated_at_unix or 0),
                "status": status or "idle",
            }
            for chat_id, trace_id, updated_at_unix, status in rows
        ]


def set_chat_attention(user_id: int, chat_id: str, needs_attention: bool) -> None:
    """Set the needs_attention column on a chat without touching updated_at.

    Uses raw SQL so the attention-only write never bumps a chat to the top of
    the recency-ordered list on its own. `(user_id, chat_id)` is unique,
    `chat_id` alone is not (public chat ids are only unique per user), so the
    predicate must include user_id or this can hit another user's same-id chat.
    """
    with get_db() as session:
        session.execute(
            text(
                "UPDATE chat SET needs_attention = :needs_attention "
                "WHERE user_id = :user_id AND chat_id = :chat_id "
                "AND needs_attention IS DISTINCT FROM :needs_attention"
            ),
            {"needs_attention": needs_attention, "user_id": user_id, "chat_id": chat_id},
        )


def clear_chat_attention(user_id: int, chat_id: str, *, session=None) -> None:
    """Clear needs_attention without touching updated_at.

    Used when a new user message is accepted into an existing chat: replying
    resolves whatever the chat was waiting on, so the marker resets atomically
    in one statement. user_id is required for the same reason as
    set_chat_attention above.
    """
    with (nullcontext(session) if session is not None else get_db()) as session:
        session.execute(
            text(
                "UPDATE chat SET needs_attention = false "
                "WHERE user_id = :user_id AND chat_id = :chat_id "
                "AND needs_attention = true"
            ),
            {"user_id": user_id, "chat_id": chat_id},
        )


def get_share_password_hash(user_id: int, chat_id: str) -> Optional[str]:
    with get_db() as session:
        row = (session.query(ChatEntity.share_password_hash)
               .filter_by(user_id=user_id, chat_id=chat_id)
               .first())
        return row[0] if row else None


def set_share_password_hash(user_id: int, chat_id: str, password_hash: Optional[str]) -> None:
    with get_db() as session:
        session.query(ChatEntity).filter_by(user_id=user_id, chat_id=chat_id).update(
            {"share_password_hash": password_hash}
        )
