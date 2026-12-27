"""Durable text-marker access for node lifecycle maintenance (todo 5124 S5).

Focuses all node maintenance markers on a small injectable store so unit-like
checks can run without a database while production uses the existing
`pipeline_lock` marker table.
"""

from __future__ import annotations

from typing import Optional

from storage.repository import pipeline_lock as lock_repo


class DatabaseMarkers:
    """Marker store backed by the shared `pipeline_lock` table."""

    def get_text(self, action: str, name: str) -> Optional[str]:
        return lock_repo.get_marker_text(action, name)

    def set_text(self, action: str, name: str, value: str) -> None:
        lock_repo.set_marker_text(action, name, value)

    def delete(self, action: str, name: str) -> None:
        lock_repo.delete_marker(action, name)

    def get_timestamp(self, action: str, name: str):
        return lock_repo.get_marker(action, name)

    def last_success(self, action: str):
        return lock_repo.last_success_at(action)
