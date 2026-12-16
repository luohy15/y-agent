"""Link download task service: pure helpers plus status transitions.

The task row is the UX view over a link-level or activity-level download unit.
`link.download_status` / `link_activity.download_status` remain the source of
truth for list icons and the dashboard; transitions keep both in sync.
"""

from typing import Optional

from storage.repository import link_download_task as task_repo
from storage.repository.link_download_task import (
    ACTIVE_STATUSES,
    ERROR_CODES,
    STALE_LEASE_SECONDS,
    TASK_STATUSES,
    TERMINAL_STATUSES,
    can_cancel,
    can_retry,
    is_stale_downloading,
    is_terminal,
    next_attempts,
    normalize_download_error,
    truncate_error_detail,
)


__all__ = [
    "ACTIVE_STATUSES",
    "ERROR_CODES",
    "STALE_LEASE_SECONDS",
    "TASK_STATUSES",
    "TERMINAL_STATUSES",
    "TaskNotFoundError",
    "TaskStateError",
    "can_cancel",
    "can_retry",
    "clear_finished_tasks",
    "enqueue_fetch_task",
    "enqueue_request_task",
    "enqueue_rss_task",
    "get_task",
    "is_run_active",
    "is_stale_downloading",
    "is_task_canceled",
    "is_terminal",
    "list_tasks",
    "mark_done",
    "mark_downloading",
    "mark_failed",
    "next_attempts",
    "normalize_download_error",
    "recover_stale_tasks",
    "retry_task",
    "truncate_error_detail",
]


class TaskNotFoundError(Exception):
    """The task does not exist for this user."""


class TaskStateError(Exception):
    """The task status does not allow this operation."""


def list_tasks(user_id: int, status: Optional[str] = None, page: int = 1, page_size: int = 25) -> dict:
    return task_repo.list_tasks(user_id, status=status, page=page, page_size=page_size)


def get_task(user_id: int, task_id: str) -> Optional[dict]:
    return task_repo.get_task(user_id, task_id)


def cancel_task(user_id: int, task_id: str) -> dict:
    outcome, task = task_repo.cancel_task(user_id, task_id)
    if outcome == "not_found":
        raise TaskNotFoundError(task_id)
    if outcome == "not_cancellable":
        raise TaskStateError("Task is not cancellable")
    return task


def retry_task(user_id: int, task_id: str) -> dict:
    outcome, task = task_repo.retry_task(user_id, task_id)
    if outcome == "not_found":
        raise TaskNotFoundError(task_id)
    if outcome == "not_retryable":
        raise TaskStateError("Task is not retryable")
    return task


def clear_finished_tasks(user_id: int) -> int:
    return task_repo.clear_finished_tasks(user_id)


def recover_stale_tasks(max_age_seconds: int = STALE_LEASE_SECONDS, now=None) -> int:
    return task_repo.recover_stale_tasks(max_age_seconds=max_age_seconds, now=now)


def enqueue_request_task(user_id: int, info: dict, options: Optional[dict] = None) -> Optional[dict]:
    """Create/reuse the queued task for one `request_downloads` result."""
    link_id = info.get("link_id")
    if not link_id:
        return None
    activity_id = info.get("activity_id") if info.get("is_activity_level") else None
    if info.get("is_activity_level") and not activity_id:
        return None
    return task_repo.enqueue_task(
        user_id,
        link_id=link_id,
        activity_id=activity_id,
        url=info.get("url") or info.get("base_url"),
        title=info.get("title"),
        source=info.get("source"),
        source_feed_id=info.get("source_feed_id"),
        options=options,
    )


def enqueue_fetch_task(
    user_id: int,
    *,
    link_id: str,
    activity_id: Optional[str],
    url: str,
    title: Optional[str],
    options: Optional[dict] = None,
) -> dict:
    """Create/reuse the queued task for an interactive `y link fetch` request."""
    return task_repo.enqueue_task(
        user_id,
        link_id=link_id,
        activity_id=activity_id,
        url=url,
        title=title,
        source="manual",
        source_feed_id=None,
        options=options,
    )


def enqueue_rss_task(user_id: int, link) -> Optional[dict]:
    """Create the queued link-level task for a newly ingested RSS link."""
    return task_repo.enqueue_task(
        user_id,
        link_id=link.link_id,
        activity_id=None,
        url=link.base_url,
        title=link.title,
        source="rss",
        source_feed_id=link.source_feed_id,
    )


def mark_downloading(user_id: int, item: dict) -> Optional[dict]:
    """Move the picked unit to `downloading`; None means it was canceled."""
    return task_repo.mark_downloading(
        user_id,
        link_id=item["link_id"],
        activity_id=item.get("activity_id") or None,
        url=item.get("url") or item.get("base_url"),
        title=item.get("title"),
        source=item.get("source"),
        source_feed_id=item.get("source_feed_id"),
        options=item.get("options"),
    )


def mark_done(
    user_id: int,
    task_id: str,
    started_at: Optional[str] = None,
    title: Optional[str] = None,
) -> bool:
    return task_repo.mark_done(user_id, task_id, started_at=started_at, title=title)


def mark_failed(
    user_id: int,
    task_id: str,
    detail: Optional[str] = None,
    error_code: Optional[str] = None,
    started_at: Optional[str] = None,
) -> bool:
    code, message = normalize_download_error(detail)
    if error_code in ERROR_CODES:
        code = error_code
    return task_repo.mark_failed(
        user_id, task_id, code, message, started_at=started_at,
    )


def is_task_canceled(user_id: int, task_id: str) -> bool:
    return task_repo.get_task_status(user_id, task_id) == "canceled"


def is_run_active(user_id: int, task_id: str, started_at: Optional[str]) -> bool:
    """True while the task is still the `downloading` run that started at `started_at`.

    A cancel or retry replaces the status/started_at, so an older in-flight
    worker run discards its result instead of overwriting the newer state.
    """
    return task_repo.is_run_active(user_id, task_id, started_at)
