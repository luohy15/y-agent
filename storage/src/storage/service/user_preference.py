"""User preference service."""

from typing import Any, Optional

from storage.dto.user_preference import UserPreference
from storage.repository import user_preference as user_pref_repo


def get_preference(user_id: int, key: str) -> Optional[UserPreference]:
    return user_pref_repo.get_preference(user_id, key)


def upsert_preference(
    user_id: int,
    key: str,
    value: Any,
    base_revision: Optional[int] = None,
) -> UserPreference:
    return user_pref_repo.upsert_preference(user_id, key, value, base_revision=base_revision)


def delete_preference(user_id: int, key: str) -> bool:
    return user_pref_repo.delete_preference(user_id, key)


LANGUAGE_KEY = "language"
# `zhs` is ISO 639-3 for Simplified Chinese. `zh` is the legacy alias written by
# the first release; it is normalized on read and write instead of rewriting rows.
LANGUAGES = ("en", "zhs")
DEFAULT_LANGUAGE = "en"
_LANGUAGE_ALIASES = {"zh": "zhs"}


def _canonical_language(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    if value in LANGUAGES:
        return value
    return _LANGUAGE_ALIASES.get(value)


def normalize_language(value: Any) -> str:
    """Map a stored or requested value onto the closed set, defaulting to English."""
    return _canonical_language(value) or DEFAULT_LANGUAGE


def get_language(user_id: int) -> str:
    """Effective language preference; missing or invalid reads as the default.

    A stored row that a newer release does not understand must never break a
    notice, so the closed set is enforced on read as well as on write.
    """
    pref = get_preference(user_id, LANGUAGE_KEY)
    return normalize_language(pref.value if pref else None)


def set_language(user_id: int, language: Optional[str]) -> str:
    """Store a language, or clear it with None/'default'; returns the effective value."""
    if language is None or language == "default":
        delete_preference(user_id, LANGUAGE_KEY)
        return DEFAULT_LANGUAGE
    canonical = _canonical_language(language)
    if canonical is None:
        raise ValueError(f"language must be one of {', '.join(LANGUAGES)} or default")
    upsert_preference(user_id, LANGUAGE_KEY, canonical)
    return canonical
