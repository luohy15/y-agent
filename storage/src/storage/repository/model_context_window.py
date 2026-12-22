"""Lookup for the global model context-window table."""

from typing import Optional

from sqlalchemy.dialects.postgresql import insert

from storage.database.base import get_db
from storage.entity.model_context_window import ModelContextWindowEntity


def list_modalities() -> dict[str, Optional[str]]:
    """Every stored model id mapped to its input modalities (None when unset)."""
    with get_db() as session:
        return {
            model: modalities
            for model, modalities in session.query(
                ModelContextWindowEntity.model, ModelContextWindowEntity.input_modalities,
            )
        }


def insert_missing(rows: list[dict]) -> list[str]:
    if not rows:
        return []
    table = ModelContextWindowEntity.__table__
    statement = insert(table).values(rows).on_conflict_do_nothing(index_elements=[table.c.model])
    with get_db() as session:
        return sorted(session.scalars(statement.returning(table.c.model)))


def fill_missing_modalities(rows: list[dict]) -> list[str]:
    """Fill a NULL `input_modalities`; a known value is never rewritten."""
    if not rows:
        return []
    filled: list[str] = []
    with get_db() as session:
        for row in rows:
            count = (
                session.query(ModelContextWindowEntity)
                .filter(
                    ModelContextWindowEntity.model == row["model"],
                    ModelContextWindowEntity.input_modalities.is_(None),
                )
                .update(
                    {ModelContextWindowEntity.input_modalities: row["input_modalities"]},
                    synchronize_session=False,
                )
            )
            if count:
                filled.append(row["model"])
    return sorted(filled)


def get_by_model(model: str) -> Optional[int]:
    """Return the window for an exact model id, or None when no row exists."""
    with get_db() as session:
        return (
            session.query(ModelContextWindowEntity.context_window)
            .filter(ModelContextWindowEntity.model == model)
            .scalar()
        )


def list_windows() -> dict[str, int]:
    """Every stored model id mapped to its context window."""
    with get_db() as session:
        return {
            model: window
            for model, window in session.query(
                ModelContextWindowEntity.model, ModelContextWindowEntity.context_window,
            )
        }


def get_modalities(model: str) -> Optional[str]:
    """Return the declared input modalities for an exact model id, if any."""
    with get_db() as session:
        return (
            session.query(ModelContextWindowEntity.input_modalities)
            .filter(ModelContextWindowEntity.model == model)
            .scalar()
        )
