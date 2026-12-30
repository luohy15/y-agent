"""Pure parsers for todo history notes and overview summaries.

`update_todo` writes notes as valid Python keyword-argument syntax, and the
awaiting transition appends a `notice:` or `fault:` clause. These helpers only
read strings or history entries; they never touch the database.
"""

import ast
from typing import Optional

CHANGED_NOTE_PREFIX = "changed: "
NOTICE_MARKER = "; notice: "
NOTICE_PREFIX = "notice: "
FAULT_MARKER = "; fault: "
FAULT_PREFIX = "fault: "


def _changed_fields(note: Optional[str]) -> dict:
    if not isinstance(note, str) or not note.startswith(CHANGED_NOTE_PREFIX):
        return {}
    body = note[len(CHANGED_NOTE_PREFIX):]
    # `notice:` / `fault:` are prose clauses appended after the keyword body.
    for marker in (NOTICE_MARKER, FAULT_MARKER):
        if marker in body:
            body = body.split(marker, 1)[0]
    try:
        call = ast.parse(f"f({body})", mode="eval").body
        return {kw.arg: ast.literal_eval(kw.value) for kw in call.keywords if kw.arg}
    except (SyntaxError, ValueError, TypeError):
        return {}


def changed_status(note: Optional[str]) -> Optional[str]:
    """Extract the new `status` value from an `update_todo` history note."""
    value = _changed_fields(note).get("status")
    return value if isinstance(value, str) else None


def changed_progress(note: Optional[str]) -> Optional[str]:
    """Extract the new `progress` value from an `update_todo` history note.

    The body is `"changed: field1=<repr>, field2=<repr>, ..."`, valid Python
    keyword-argument syntax by construction, so it round-trips through ast
    parsing exactly. Returns None when the note is not in that format, has no
    `progress` key, or fails to parse (a `created` / `pinned` note uses another
    format).
    """
    value = _changed_fields(note).get("progress")
    return value if isinstance(value, str) else None


def _entry_value(entry, key):
    if isinstance(entry, dict):
        return entry.get(key)
    return getattr(entry, key, None)


def _entry_unix(entry) -> Optional[int]:
    value = _entry_value(entry, "unix_timestamp")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def latest_progress(history) -> tuple[Optional[int], Optional[str]]:
    """Return `(unix_timestamp, progress)` for the newest progress entry."""
    for entry in reversed(history or []):
        value = changed_progress(_entry_value(entry, "note"))
        if value is not None:
            return _entry_unix(entry), value
    return None, None


def _clause(note: str, marker: str, prefix: str) -> Optional[str]:
    if marker in note:
        text = note.split(marker, 1)[1]
    elif note.startswith(prefix):
        text = note[len(prefix):]
    else:
        return None
    for other in (NOTICE_MARKER, FAULT_MARKER):
        if other != marker and other in text:
            text = text.split(other, 1)[0]
    text = text.strip()
    return text or None


def awaiting_notice(history) -> tuple[Optional[int], Optional[str]]:
    """Return `(waiting_since_unix, note)` for the current awaiting epoch.

    The epoch starts at the newest history entry whose changed `status` is
    `awaiting`, so a resumed todo's earlier notice is never reused. The note is
    that epoch's latest `notice:` clause, falling back to its latest `fault:`
    text, then to empty. Returns `(None, None)` without an awaiting entry.
    """
    entries = list(history or [])
    epoch_index = None
    for index in range(len(entries) - 1, -1, -1):
        note = _entry_value(entries[index], "note")
        if _changed_fields(note).get("status") == "awaiting":
            epoch_index = index
            break
    if epoch_index is None:
        return None, None

    notice = fault = None
    for entry in entries[epoch_index:]:
        note = _entry_value(entry, "note")
        if not isinstance(note, str):
            continue
        value = _clause(note, NOTICE_MARKER, NOTICE_PREFIX)
        if value:
            notice = value
        value = _clause(note, FAULT_MARKER, FAULT_PREFIX)
        if value:
            fault = value
    return _entry_unix(entries[epoch_index]), notice or fault


def summarize(text: Optional[str], cap: int) -> str:
    """Collapse whitespace and bound `text` to `cap` characters (ellipsis included)."""
    if text is None:
        return ""
    flat = " ".join(str(text).split())
    if cap <= 0:
        return ""
    if len(flat) <= cap:
        return flat
    if cap == 1:
        return "\u2026"
    return flat[:cap - 1] + "\u2026"
