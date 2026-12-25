"""Function-based english_word repository using SQLAlchemy sessions."""

from typing import Dict, List, Optional, Sequence, Set, Tuple

from sqlalchemy import func, or_

from storage.database.base import get_db
from storage.dto.english_word import EnglishWord
from storage.entity.english_word import EnglishWordEntity
from storage.entity.english_word_capture import EnglishWordCaptureEntity
from storage.util import apply_time_filter, generate_id, get_unix_timestamp, get_utc_iso8601_timestamp


VALID_STATUSES = ("unseen", "known", "unknown")
VALID_CAPTURE_SOURCES = ("translate", "lookup")


def _entity_to_dto(entity: EnglishWordEntity, capture: Optional[Dict] = None) -> EnglishWord:
    marked_unix = entity.marked_at_unix
    ignored_unix = entity.ignored_at_unix
    review_due = entity.review_due_unix
    reviewed_unix = entity.reviewed_at_unix
    review_step = entity.review_step
    definition_generated = entity.definition_generated_at_unix
    rank = entity.rank
    return EnglishWord(
        word_id=entity.word_id,
        word=entity.word,
        rank=int(rank) if rank is not None else None,
        status=entity.status,
        display_word=entity.display_word,
        marked_at=entity.marked_at,
        marked_at_unix=int(marked_unix) if marked_unix is not None else None,
        ignored_at=entity.ignored_at,
        ignored_at_unix=int(ignored_unix) if ignored_unix is not None else None,
        review_due_unix=int(review_due) if review_due is not None else None,
        review_step=int(review_step) if review_step is not None else 0,
        reviewed_at_unix=int(reviewed_unix) if reviewed_unix is not None else None,
        definition_en=entity.definition_en,
        definition_zh=entity.definition_zh,
        definition_generated_at_unix=(
            int(definition_generated) if definition_generated is not None else None
        ),
        capture=capture,
        created_at=entity.created_at if entity.created_at else None,
        updated_at=entity.updated_at if entity.updated_at else None,
        created_at_unix=entity.created_at_unix if entity.created_at_unix else None,
        updated_at_unix=entity.updated_at_unix if entity.updated_at_unix else None,
    )


def _capture_to_dict(capture: EnglishWordCaptureEntity) -> Dict:
    return {
        "source": capture.source,
        "source_ref": capture.source_ref,
        "source_text": capture.source_text,
        "result_text": capture.result_text,
        "source_created_at_unix": capture.source_created_at_unix,
    }


def _latest_captures(session, row_ids: Sequence[int]) -> Dict[int, Dict]:
    if not row_ids:
        return {}
    captures: Dict[int, Dict] = {}
    rows = (
        session.query(EnglishWordCaptureEntity)
        .filter(EnglishWordCaptureEntity.word_pk.in_(list(row_ids)))
        .order_by(
            EnglishWordCaptureEntity.source_created_at_unix.desc().nullslast(),
            EnglishWordCaptureEntity.id.desc(),
        )
        .all()
    )
    for row in rows:
        if row.word_pk not in captures:
            captures[row.word_pk] = _capture_to_dict(row)
    return captures


def list_words(
    user_id: int,
    status: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    on: Optional[str] = None,
    from_: Optional[str] = None,
    to: Optional[str] = None,
    created_on: Optional[str] = None,
    created_from: Optional[str] = None,
    created_to: Optional[str] = None,
    updated_on: Optional[str] = None,
    updated_from: Optional[str] = None,
    updated_to: Optional[str] = None,
) -> List[EnglishWord]:
    with get_db() as session:
        q = session.query(EnglishWordEntity).filter_by(user_id=user_id)
        q = q.filter(EnglishWordEntity.ignored_at.is_(None))
        if status:
            q = q.filter_by(status=status)
        # Canonical time field for list: marked_at
        q = apply_time_filter(q, EnglishWordEntity.marked_at, on=on, from_=from_, to=to)
        q = apply_time_filter(
            q, EnglishWordEntity.created_at,
            on=created_on, from_=created_from, to=created_to,
        )
        q = apply_time_filter(
            q, EnglishWordEntity.updated_at,
            on=updated_on, from_=updated_from, to=updated_to,
        )
        rows = (
            q.order_by(EnglishWordEntity.rank.asc())
            .offset(offset)
            .limit(limit)
            .all()
        )
        captures = _latest_captures(session, [r.id for r in rows])
        return [_entity_to_dto(r, captures.get(r.id)) for r in rows]


def mark_words(
    user_id: int,
    status: str,
    word_ids: Optional[Sequence[str]] = None,
    words: Optional[Sequence[str]] = None,
) -> List[EnglishWord]:
    ids = [w for w in (word_ids or []) if w]
    word_values = [w.lower() for w in (words or []) if w]
    if not ids and not word_values:
        return []
    now = get_utc_iso8601_timestamp()
    now_unix = get_unix_timestamp()
    with get_db() as session:
        q = session.query(EnglishWordEntity).filter_by(user_id=user_id)
        conds = []
        if ids:
            conds.append(EnglishWordEntity.word_id.in_(ids))
        if word_values:
            conds.append(EnglishWordEntity.word.in_(word_values))
        q = q.filter(or_(*conds))
        rows = q.all()
        for row in rows:
            row.status = status
            row.marked_at = now
            row.marked_at_unix = now_unix
            if status == "unknown":
                row.review_step = 0
                row.review_due_unix = None
        session.flush()
        captures = _latest_captures(session, [r.id for r in rows])
        return [_entity_to_dto(r, captures.get(r.id)) for r in rows]


def ignore_words(
    user_id: int,
    words: Optional[Sequence[str]] = None,
    word_ids: Optional[Sequence[str]] = None,
) -> List[EnglishWord]:
    ids = [w for w in (word_ids or []) if w]
    word_values = [w for w in (words or []) if w]
    if not ids and not word_values:
        return []
    now = get_utc_iso8601_timestamp()
    now_unix = get_unix_timestamp()
    with get_db() as session:
        q = session.query(EnglishWordEntity).filter_by(user_id=user_id)
        conds = []
        if ids:
            conds.append(EnglishWordEntity.word_id.in_(ids))
        if word_values:
            conds.append(EnglishWordEntity.word.in_(word_values))
        q = q.filter(or_(*conds))
        rows = q.all()
        for row in rows:
            row.ignored_at = now
            row.ignored_at_unix = now_unix
        session.flush()
        captures = _latest_captures(session, [r.id for r in rows])
        return [_entity_to_dto(r, captures.get(r.id)) for r in rows]


def word_states(user_id: int, words: Sequence[str]) -> Dict[str, Dict]:
    keys = [w for w in words if w]
    if not keys:
        return {}
    with get_db() as session:
        rows = (
            session.query(EnglishWordEntity.word, EnglishWordEntity.word_id, EnglishWordEntity.ignored_at)
            .filter(EnglishWordEntity.user_id == user_id, EnglishWordEntity.word.in_(keys))
            .all()
        )
        return {
            word: {"word_id": word_id, "ignored": ignored_at is not None}
            for word, word_id, ignored_at in rows
        }


def existing_capture_refs(user_id: int, refs: Sequence[Tuple[str, str]]) -> Set[Tuple[str, str]]:
    source_refs = [ref for _, ref in refs if ref]
    if not source_refs:
        return set()
    with get_db() as session:
        rows = (
            session.query(EnglishWordCaptureEntity.source, EnglishWordCaptureEntity.source_ref)
            .filter(
                EnglishWordCaptureEntity.user_id == user_id,
                EnglishWordCaptureEntity.source_ref.in_(source_refs),
            )
            .all()
        )
        wanted = set(refs)
        return {(source, ref) for source, ref in rows if (source, ref) in wanted}


def preview_capture(user_id: int, *, word: str, source: str, source_ref: str) -> Dict:
    with get_db() as session:
        duplicate = (
            session.query(EnglishWordCaptureEntity.id)
            .filter_by(user_id=user_id, source=source, source_ref=source_ref)
            .first()
        )
        if duplicate is not None:
            row = session.query(EnglishWordEntity).filter_by(user_id=user_id, word=word).first()
            return {
                "state": "duplicate",
                "word_id": row.word_id if row is not None else None,
            }
        row = session.query(EnglishWordEntity).filter_by(user_id=user_id, word=word).first()
        if row is None:
            return {"state": "new", "word_id": None}
        if row.ignored_at is not None:
            return {"state": "ignored", "word_id": row.word_id}
        return {"state": "existing", "word_id": row.word_id}


def capture_word(
    user_id: int,
    *,
    word: str,
    display_word: str,
    source: str,
    source_ref: str,
    source_text: str,
    result_text: str = "",
    source_created_at_unix: Optional[int] = None,
) -> Dict:
    """Record one capture; insert or re-queue its word unless it is ignored."""
    now = get_utc_iso8601_timestamp()
    now_unix = get_unix_timestamp()
    with get_db() as session:
        duplicate = (
            session.query(EnglishWordCaptureEntity)
            .filter_by(user_id=user_id, source=source, source_ref=source_ref)
            .first()
        )
        if duplicate is not None:
            row = session.query(EnglishWordEntity).filter_by(user_id=user_id, word=word).first()
            return {
                "captured": False,
                "candidate": True,
                "reason": "duplicate",
                "word": word,
                "word_id": row.word_id if row is not None else None,
            }
        row = session.query(EnglishWordEntity).filter_by(user_id=user_id, word=word).first()
        if row is not None and row.ignored_at is not None:
            return {
                "captured": False,
                "candidate": True,
                "reason": "ignored",
                "word": word,
                "word_id": row.word_id,
            }
        created_word = False
        if row is None:
            existing_ids = {
                word_id
                for (word_id,) in session.query(EnglishWordEntity.word_id)
                .filter_by(user_id=user_id)
                .all()
            }
            word_id = generate_id()
            while word_id in existing_ids:
                word_id = generate_id()
            row = EnglishWordEntity(
                user_id=user_id,
                word_id=word_id,
                word=word,
                display_word=display_word,
                rank=None,
                status="unknown",
                marked_at=now,
                marked_at_unix=now_unix,
                review_step=0,
                review_due_unix=None,
            )
            session.add(row)
            session.flush()
            created_word = True
        else:
            if not row.display_word:
                row.display_word = display_word
            if row.status != "unknown":
                row.status = "unknown"
                row.marked_at = now
                row.marked_at_unix = now_unix
            row.review_step = 0
            row.review_due_unix = None
        capture = EnglishWordCaptureEntity(
            user_id=user_id,
            word_pk=row.id,
            source=source,
            source_ref=source_ref,
            source_text=source_text,
            result_text=result_text,
            source_created_at_unix=source_created_at_unix,
        )
        session.add(capture)
        session.flush()
        return {
            "captured": True,
            "candidate": True,
            "reason": "captured",
            "created": created_word,
            "word": word,
            "display_word": display_word,
            "word_id": row.word_id,
        }


def list_due_words(user_id: int, now_unix: int, limit: int = 50) -> List[EnglishWord]:
    with get_db() as session:
        rows = (
            session.query(EnglishWordEntity)
            .filter(
                EnglishWordEntity.user_id == user_id,
                EnglishWordEntity.status == "unknown",
                EnglishWordEntity.ignored_at.is_(None),
                or_(
                    EnglishWordEntity.review_due_unix.is_(None),
                    EnglishWordEntity.review_due_unix <= int(now_unix),
                ),
            )
            .order_by(
                EnglishWordEntity.review_due_unix.asc().nullsfirst(),
                func.coalesce(EnglishWordEntity.review_due_unix, 0).asc(),
                EnglishWordEntity.rank.asc().nullslast(),
                EnglishWordEntity.id.asc(),
            )
            .limit(limit)
            .all()
        )
        captures = _latest_captures(session, [r.id for r in rows])
        return [_entity_to_dto(r, captures.get(r.id)) for r in rows]


def get_unknown_word(user_id: int, word_id: str) -> Optional[EnglishWord]:
    with get_db() as session:
        row = (
            session.query(EnglishWordEntity)
            .filter_by(user_id=user_id, word_id=word_id, status="unknown")
            .filter(EnglishWordEntity.ignored_at.is_(None))
            .first()
        )
        if row is None:
            return None
        return _entity_to_dto(row, _latest_captures(session, [row.id]).get(row.id))


def get_word(user_id: int, word_id: str) -> Optional[EnglishWord]:
    with get_db() as session:
        row = (
            session.query(EnglishWordEntity)
            .filter_by(user_id=user_id, word_id=word_id)
            .first()
        )
        if row is None:
            return None
        return _entity_to_dto(row, _latest_captures(session, [row.id]).get(row.id))


def save_definition(
    user_id: int,
    word_id: str,
    definition_en: str,
    definition_zh: str,
    generated_at_unix: int,
) -> Optional[EnglishWord]:
    with get_db() as session:
        row = (
            session.query(EnglishWordEntity)
            .filter_by(user_id=user_id, word_id=word_id)
            .first()
        )
        if row is None:
            return None
        row.definition_en = definition_en
        row.definition_zh = definition_zh
        row.definition_generated_at_unix = int(generated_at_unix)
        session.flush()
        return _entity_to_dto(row, _latest_captures(session, [row.id]).get(row.id))


def apply_review_grade(
    user_id: int,
    word_id: str,
    grade: str,
    state: Dict,
    now_unix: int,
) -> Optional[EnglishWord]:
    now = get_utc_iso8601_timestamp()
    with get_db() as session:
        row = (
            session.query(EnglishWordEntity)
            .filter_by(user_id=user_id, word_id=word_id, status="unknown")
            .filter(EnglishWordEntity.ignored_at.is_(None))
            .first()
        )
        if row is None:
            return None
        row.reviewed_at_unix = int(now_unix)
        if grade == "known":
            row.status = "known"
            row.marked_at = now
            row.marked_at_unix = int(now_unix)
        else:
            row.review_step = int(state["review_step"])
            row.review_due_unix = int(state["review_due_unix"])
        session.flush()
        return _entity_to_dto(row, _latest_captures(session, [row.id]).get(row.id))


def stats(user_id: int) -> Dict:
    now_unix = get_unix_timestamp()
    with get_db() as session:
        base = session.query(EnglishWordEntity).filter(
            EnglishWordEntity.user_id == user_id,
            EnglishWordEntity.status == "unknown",
            EnglishWordEntity.ignored_at.is_(None),
        )
        unknown_count = base.count()
        due_count = base.filter(
            or_(
                EnglishWordEntity.review_due_unix.is_(None),
                EnglishWordEntity.review_due_unix <= now_unix,
            )
        ).count()
        next_due = base.filter(
            EnglishWordEntity.review_due_unix > now_unix,
        ).with_entities(func.min(EnglishWordEntity.review_due_unix)).scalar()
    return {
        "unknown_count": int(unknown_count),
        "due_count": int(due_count),
        "next_due_unix": int(next_due) if next_due is not None else None,
    }
