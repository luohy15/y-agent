"""Link-todo relation service."""

from typing import List
from storage.repository import link as link_repo
from storage.repository import link_todo_relation as relation_repo
from storage.repository import todo as todo_repo
from storage.service import tag as tag_service


def _canonical_todo_id(user_id: int, todo_id: str) -> str:
    """Resolve an owner todo_id or global_id to the stored numeric todo_id."""
    todo = todo_repo.get_todo(user_id, todo_id)
    return todo.todo_id if todo is not None else todo_id


def create_relation(user_id: int, activity_id: str, todo_id: str) -> bool:
    return relation_repo.create_relation(user_id, activity_id, _canonical_todo_id(user_id, todo_id))


def batch_create_relations(user_id: int, activity_ids: List[str], todo_id: str) -> int:
    return relation_repo.batch_create_relations(
        user_id, activity_ids, _canonical_todo_id(user_id, todo_id)
    )


def delete_relation(user_id: int, activity_id: str, todo_id: str) -> bool:
    return relation_repo.delete_relation(user_id, activity_id, _canonical_todo_id(user_id, todo_id))


def list_by_todo(user_id: int, todo_id: str) -> List[str]:
    return relation_repo.list_by_todo(user_id, _canonical_todo_id(user_id, todo_id))


def list_by_activity(user_id: int, activity_id: str) -> List[str]:
    return relation_repo.list_by_activity(user_id, activity_id)


def list_links_for_todo(user_id: int, todo_id: str) -> List[dict]:
    """Return related links with tags, preserving relation order.

    A relation whose activity row is gone is skipped.
    """
    activity_ids = relation_repo.list_by_todo(user_id, _canonical_todo_id(user_id, todo_id))
    if not activity_ids:
        return []
    links_by_id = {
        link.activity_id: link
        for link in link_repo.get_links_by_activity_ids(user_id, activity_ids)
    }
    result = []
    for activity_id in activity_ids:
        link = links_by_id.get(activity_id)
        if link is None:
            continue
        result.append({
            "activity_id": link.activity_id,
            "link_id": link.link_id,
            "title": link.title,
            "base_url": link.base_url,
            "url": link.url,
            "tags": tag_service.list_tags(user_id, "link", link.activity_id),
        })
    return result
