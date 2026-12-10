"""User preference service."""

from typing import Any, NamedTuple, Optional

from storage.dto.user_preference import UserPreference
from storage.repository import user_preference as user_pref_repo


def get_preference(user_id: int, key: str) -> Optional[UserPreference]:
    return user_pref_repo.get_preference(user_id, key)


def get_preferences(user_id: int, keys: list[str]) -> dict[str, UserPreference]:
    return user_pref_repo.get_preferences(user_id, keys)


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


# Per-task language (todo 4687). A todo may carry its own value; NULL inherits
# the owner's account preference. The order lives here and nowhere else.
SOURCE_TODO = "todo"
SOURCE_ACCOUNT = "account"


def _canonical_task_language(value: Any) -> Optional[str]:
    """Lenient read mapping: NULL, empty, `default` and unknown values mean inherit."""
    if not isinstance(value, str):
        return None
    if value in LANGUAGES:
        return value
    return _LANGUAGE_ALIASES.get(value)


def normalize_task_language(value: Any) -> Optional[str]:
    """Validate a requested task language: None clears it (inherits the account).

    Accepts the closed set plus the legacy `zh` alias; `default` and an empty
    string clear it. An unknown non-empty value is a caller error, never a
    silent inherit.
    """
    if value is None or value == "default" or (isinstance(value, str) and not value.strip()):
        return None
    canonical = _canonical_language(value)
    if canonical is None:
        raise ValueError(f"language must be one of {', '.join(LANGUAGES)} or default")
    return canonical


def resolve_language(user_id: int, task_language: Any = None) -> str:
    """The one resolution order: task language, else account preference, else `en`.

    A stored value this release does not understand is inert, so a newer
    writer can never fail a launch or a notice.
    """
    return _canonical_task_language(task_language) or get_language(user_id)


class LanguageDescription(NamedTuple):
    language: str
    source: str  # SOURCE_TODO / SOURCE_ACCOUNT


def describe_language(user_id: int, task_language: Any = None, *,
                      account_language: Optional[str] = None) -> LanguageDescription:
    """The resolved language plus where it came from, for display surfaces.

    `account_language` lets a batch caller pass the account value it already
    read, so a list surface needs one preference read, not one per row.
    """
    task = _canonical_task_language(task_language)
    if task is not None:
        return LanguageDescription(task, SOURCE_TODO)
    return LanguageDescription(account_language or get_language(user_id), SOURCE_ACCOUNT)


def resolve_trace_language(user_id: int, trace_id: Optional[str]) -> str:
    """Resolve a trace's language from its todo row, narrowed to one column read.

    Used at the launch boundary and by trace-scoped notices, so a dispatched
    child inherits the task language with no dispatch-side flag.
    """
    from storage.repository import todo as todo_repo

    if not trace_id:
        return get_language(user_id)
    return resolve_language(user_id, todo_repo.find_language(user_id, trace_id))
