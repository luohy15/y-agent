"""Note-todo relation service.

Single source of the association path rule (todo 4792): a relation whose
normalized content_key lives under another associated key is redundant, and a
relation whose normalized key duplicates another relation on the same todo is
redundant too. All checks are lexical, case-sensitive and stat-free.
"""

import posixpath
from typing import Any, Dict, List, Optional

from storage.database.base import get_db
from storage.repository import note as note_repo
from storage.repository import note_todo_relation as relation_repo
from storage.repository import todo as todo_repo

SAMPLE_LIMIT = 20


def normalize_content_key(content_key: str) -> str:
    """Canonicalize a content_key for matching: collapse `.`/`..`/slashes and
    drop trailing slashes (case-sensitive)."""
    if not content_key:
        return ""
    return posixpath.normpath(content_key)


def _is_matchable_key(normalized_key: str) -> bool:
    """Only relative keys that stay inside the home participate in coverage."""
    if not normalized_key or normalized_key == ".":
        return False
    if normalized_key.startswith("/"):
        return False
    if normalized_key == ".." or normalized_key.startswith("../"):
        return False
    return True


def is_covered(key: str, directory: str) -> bool:
    """True when `key` is strictly below `directory` on a directory boundary."""
    normalized_key = normalize_content_key(key)
    normalized_dir = normalize_content_key(directory)
    if not _is_matchable_key(normalized_key) or not _is_matchable_key(normalized_dir):
        return False
    return normalized_key.startswith(normalized_dir + "/")


def partition_redundant(relations: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """Partition relations into kept and redundant entries.

    Relations are grouped by `todo_id` when present (so different todos never
    affect each other); entries without `todo_id` form one group. Each relation
    is a dict with `note_id` and `content_key` (None for a missing/deleted note,
    which is kept untouched). Duplicate normalized keys keep the smallest
    note_id and mark the rest `duplicate_key`; a distinct key under another
    associated key is marked `covered_by_dir` against the shortest covering key.
    """
    groups: Dict[Any, List[tuple]] = {}
    for index, relation in enumerate(relations):
        groups.setdefault(relation.get("todo_id"), []).append((index, relation))

    classifications: Dict[int, Dict[str, Any]] = {}
    for items in groups.values():
        grouped: Dict[str, List[tuple]] = {}
        for index, relation in items:
            key = relation.get("content_key")
            if key is None:
                continue
            grouped.setdefault(normalize_content_key(key), []).append((index, relation))

        representatives: Dict[str, tuple] = {}
        for normalized_key, entries in grouped.items():
            ordered = sorted(entries, key=lambda pair: str(pair[1].get("note_id", "")))
            representatives[normalized_key] = ordered[0]
            for index, _ in ordered[1:]:
                classifications[index] = {
                    "normalized_key": normalized_key,
                    "reason": "duplicate_key",
                    "covering_key": normalized_key,
                    "covering_note_id": ordered[0][1].get("note_id"),
                }

        for normalized_key, (rep_index, _) in representatives.items():
            coverers = [
                other_key
                for other_key in representatives
                if other_key != normalized_key and is_covered(normalized_key, other_key)
            ]
            if not coverers:
                continue
            covering_key = sorted(coverers, key=lambda key: (len(key), key))[0]
            classifications[rep_index] = {
                "normalized_key": normalized_key,
                "reason": "covered_by_dir",
                "covering_key": covering_key,
                "covering_note_id": representatives[covering_key][1].get("note_id"),
            }

    kept: List[Dict[str, Any]] = []
    redundant: List[Dict[str, Any]] = []
    for index, relation in enumerate(relations):
        meta = classifications.get(index)
        if relation.get("content_key") is None or meta is None:
            kept.append(relation)
            continue
        item = dict(relation)
        item.update(meta)
        redundant.append(item)
    return {"kept": kept, "redundant": redundant}


def _canonical_todo_id(user_id: int, todo_id: str) -> str:
    """Resolve an owner todo_id or global_id to the stored numeric todo_id."""
    todo = todo_repo.get_todo(user_id, todo_id)
    return todo.todo_id if todo is not None else todo_id


def create_relation(user_id: int, note_id: str, todo_id: str) -> bool:
    return relation_repo.create_relation(user_id, note_id, _canonical_todo_id(user_id, todo_id))


def delete_relation(user_id: int, note_id: str, todo_id: str) -> bool:
    return relation_repo.delete_relation(user_id, note_id, _canonical_todo_id(user_id, todo_id))


def list_by_todo(user_id: int, todo_id: str) -> List[str]:
    return relation_repo.list_by_todo(user_id, _canonical_todo_id(user_id, todo_id))


def list_by_note(user_id: int, note_id: str) -> List[str]:
    return relation_repo.list_by_note(user_id, note_id)


def _note_keys(user_id: int, note_ids: List[str], *, session=None) -> Dict[str, str]:
    unique_ids = list(dict.fromkeys(note_ids))
    if not unique_ids:
        return {}
    notes = note_repo.get_notes_by_ids(user_id, unique_ids, session=session)
    return {note.note_id: note.content_key for note in notes}


def _todo_entries(user_id: int, todo_id: str, *, session=None) -> List[Dict[str, Any]]:
    note_ids = relation_repo.list_by_todo(user_id, todo_id, session=session)
    keys = _note_keys(user_id, note_ids, session=session)
    return [
        {"note_id": note_id, "content_key": keys.get(note_id)}
        for note_id in note_ids
    ]


def list_visible_note_ids(user_id: int, todo_id: str) -> List[str]:
    """Return the todo's non-redundant relation note_ids in relation order."""
    canonical_todo_id = _canonical_todo_id(user_id, todo_id)
    entries = _todo_entries(user_id, canonical_todo_id)
    return [entry["note_id"] for entry in partition_redundant(entries)["kept"]]


def _check_candidate(
    todo_id: str,
    entries: List[Dict[str, Any]],
    note_id: Optional[str],
    content_key: Optional[str],
) -> Dict[str, Any]:
    normalized_key = (
        normalize_content_key(content_key) if content_key is not None else None
    )
    existing = []
    for entry in entries:
        key = entry.get("content_key")
        if key is None:
            continue
        existing.append((entry, normalize_content_key(key)))

    result: Dict[str, Any] = {
        "ok": True,
        "created": False,
        "pruned": 0,
        "action": "create",
        "reason": None,
        "note_id": note_id,
        "todo_id": todo_id,
        "content_key": normalized_key,
        "covering_key": None,
        "covering_note_id": None,
        "covered": [],
    }
    if normalized_key is None:
        return result

    if _is_matchable_key(normalized_key):
        coverers = [
            (entry, key)
            for entry, key in existing
            if is_covered(normalized_key, key)
        ]
        if coverers:
            covering_key = sorted(
                (key for _, key in coverers), key=lambda key: (len(key), key)
            )[0]
            covering_note_id = sorted(
                str(entry.get("note_id"))
                for entry, key in coverers
                if key == covering_key
            )[0]
            result.update({
                "ok": False,
                "action": "covered_by_dir",
                "reason": "covered_by_dir",
                "covering_key": covering_key,
                "covering_note_id": covering_note_id,
            })
            return result

    same_key = [
        (entry, key) for entry, key in existing if key == normalized_key
    ]
    if note_id is not None and any(
        entry.get("note_id") == note_id for entry, _ in same_key
    ):
        result["action"] = "exists"
        return result
    if same_key:
        kept_note_id = sorted(str(entry.get("note_id")) for entry, _ in same_key)[0]
        result.update({
            "ok": False,
            "action": "duplicate_key",
            "reason": "duplicate_key",
            "covering_key": normalized_key,
            "covering_note_id": kept_note_id,
        })
        return result

    if _is_matchable_key(normalized_key):
        covered = [
            {
                "note_id": entry.get("note_id"),
                "content_key": entry.get("content_key"),
            }
            for entry, key in existing
            if entry.get("note_id") != note_id and is_covered(key, normalized_key)
        ]
        covered.sort(
            key=lambda item: (
                normalize_content_key(item.get("content_key") or ""),
                str(item.get("note_id")),
            )
        )
        result["covered"] = covered
    return result


def check_relation(
    user_id: int,
    todo_id: str,
    *,
    content_key: Optional[str] = None,
    note_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Preflight a relation without writing.

    Accepts either a raw `content_key` (before a note row exists) or a
    `note_id`. Returns the structured create shape with `ok=False` for a
    `covered_by_dir` or `duplicate_key` rejection and `covered` for a new
    directory that would cover existing file relations.
    """
    if content_key is None and note_id is None:
        raise ValueError("content_key or note_id is required")
    canonical_todo_id = _canonical_todo_id(user_id, todo_id)
    if content_key is not None:
        if note_id is None:
            existing_note = note_repo.get_note_by_content_key(user_id, content_key)
            if existing_note is not None:
                note_id = existing_note.note_id
    else:
        content_key = _note_keys(user_id, [note_id]).get(note_id)
    entries = _todo_entries(user_id, canonical_todo_id)
    return _check_candidate(canonical_todo_id, entries, note_id, content_key)


def create_relation_checked(
    user_id: int,
    note_id: str,
    todo_id: str,
    *,
    prune: bool = False,
) -> Dict[str, Any]:
    """Create a relation unless it is redundant; return the structured result.

    A `covered_by_dir` or `duplicate_key` rejection writes nothing. Adding a
    directory that covers existing file relations succeeds and lists them in
    `covered`; `prune=True` deletes those relations in the same transaction.
    """
    canonical_todo_id = _canonical_todo_id(user_id, todo_id)
    with get_db() as session:
        entries = _todo_entries(user_id, canonical_todo_id, session=session)
        content_key = _note_keys(user_id, [note_id], session=session).get(note_id)
        result = _check_candidate(
            canonical_todo_id, entries, note_id, content_key
        )
        if not result["ok"] or result["action"] == "exists":
            return result

        pruned = 0
        if prune and result["covered"]:
            for item in result["covered"]:
                if relation_repo.delete_relation(
                    user_id, item["note_id"], canonical_todo_id, session=session
                ):
                    pruned += 1
        created = relation_repo.create_relation(
            user_id, note_id, canonical_todo_id, session=session
        )
        if not created:
            session.rollback()
            result.update({
                "ok": False,
                "created": False,
                "pruned": 0,
                "action": "duplicate_key",
                "reason": "duplicate_key",
                "covering_key": result["content_key"],
                "covered": [],
            })
            return result
        result["created"] = True
        result["pruned"] = pruned
        return result


def prune_redundant(
    user_id: int,
    todo_id: Optional[str] = None,
    apply: bool = False,
) -> Dict[str, Any]:
    """Report (and with `apply=True` delete) redundant relations for a user.

    `todo_id` scopes the scan to one todo. Nothing is deleted unless `apply`
    is true; the result reports per-category counts, todo counts and samples.
    """
    canonical_todo_id = (
        _canonical_todo_id(user_id, todo_id) if todo_id is not None else None
    )
    with get_db() as session:
        pairs = relation_repo.list_relations(
            user_id, canonical_todo_id, session=session
        )
        keys = _note_keys(user_id, [note_id for note_id, _ in pairs], session=session)
        by_todo: Dict[str, List[Dict[str, Any]]] = {}
        for note_id, rel_todo_id in pairs:
            by_todo.setdefault(rel_todo_id, []).append({
                "note_id": note_id,
                "content_key": keys.get(note_id),
            })

        items_by_reason: Dict[str, List[Dict[str, Any]]] = {
            "covered_by_dir": [],
            "duplicate_key": [],
        }
        for rel_todo_id in sorted(by_todo):
            partitioned = partition_redundant(by_todo[rel_todo_id])
            for relation in partitioned["redundant"]:
                items_by_reason[relation["reason"]].append({
                    "todo_id": rel_todo_id,
                    "note_id": relation.get("note_id"),
                    "content_key": relation.get("content_key"),
                    "covering_key": relation.get("covering_key"),
                    "covering_note_id": relation.get("covering_note_id"),
                })
        for items in items_by_reason.values():
            items.sort(
                key=lambda item: (
                    str(item.get("todo_id")),
                    normalize_content_key(item.get("content_key") or ""),
                    str(item.get("note_id")),
                )
            )

        deleted = 0
        if apply:
            for items in items_by_reason.values():
                for item in items:
                    if relation_repo.delete_relation(
                        user_id,
                        item["note_id"],
                        item["todo_id"],
                        session=session,
                    ):
                        deleted += 1

    def _category(items: List[Dict[str, Any]]) -> Dict[str, Any]:
        return {
            "relations": len(items),
            "todos": len({str(item["todo_id"]) for item in items}),
            "samples": items[:SAMPLE_LIMIT],
        }

    all_items = items_by_reason["covered_by_dir"] + items_by_reason["duplicate_key"]
    return {
        "apply": bool(apply),
        "todo_id": canonical_todo_id,
        "covered_by_dir": _category(items_by_reason["covered_by_dir"]),
        "duplicate_key": _category(items_by_reason["duplicate_key"]),
        "total_relations": len(all_items),
        "total_todos": len({str(item["todo_id"]) for item in all_items}),
        "deleted": deleted,
    }
