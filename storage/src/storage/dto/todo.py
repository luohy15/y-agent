from dataclasses import dataclass
from typing import Dict, List, Optional
from datetime import datetime
from storage.todo_sla import is_overdue
from storage.util import local_today

@dataclass
class TodoHistoryEntry:
    timestamp: str
    unix_timestamp: int
    action: str
    note: Optional[str] = None

    @classmethod
    def from_dict(cls, data: Dict) -> 'TodoHistoryEntry':
        unix_timestamp = data.get('unix_timestamp')
        if unix_timestamp is None:
            dt = datetime.strptime(data['timestamp'].split('+')[0], "%Y-%m-%dT%H:%M:%S")
            unix_timestamp = int(dt.timestamp() * 1000)
        else:
            unix_timestamp = int(unix_timestamp)
        return cls(
            timestamp=data['timestamp'],
            unix_timestamp=unix_timestamp,
            action=data['action'],
            note=data.get('note'),
        )

    def to_dict(self) -> Dict:
        result = {'timestamp': self.timestamp, 'unix_timestamp': self.unix_timestamp, 'action': self.action}
        if self.note is not None:
            result['note'] = self.note
        return result

@dataclass
class Todo:
    todo_id: str
    name: str
    global_id: Optional[str] = None
    desc: Optional[str] = None
    tags: Optional[List[str]] = None
    due_date: Optional[str] = None
    sla_due_at: Optional[str] = None
    priority: Optional[str] = None
    # Optional per-task language (todo 4687). NULL inherits the owner preference.
    language: Optional[str] = None
    # Read-only display metadata filled by `storage.service.todo.attach_language`:
    # the resolved value and where it came from (`todo` / `account`).
    effective_language: Optional[str] = None
    language_source: Optional[str] = None
    pinned: bool = False
    status: str = "pending"
    handle_chat: Optional[str] = None
    machine_wait: Optional[Dict] = None
    progress: Optional[str] = None
    completed_at: Optional[str] = None
    leader_chat: Optional[str] = None
    leader_claimed_at: Optional[str] = None
    leader_state: Optional[str] = None
    history: Optional[List[TodoHistoryEntry]] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    created_at_unix: Optional[int] = None
    updated_at_unix: Optional[int] = None
    # Read-only display metadata (todo 3793 / 3797). Not stored on the todo row.
    next_wakeup_at_unix: Optional[int] = None
    has_pending_release_waiter: bool = False
    # Derived runtime evidence (todo 4070). Never read from a request payload.
    runtime: Optional[Dict] = None

    @classmethod
    def from_dict(cls, data: Dict) -> 'Todo':
        history = data.get('history')
        if history:
            history = [TodoHistoryEntry.from_dict(h) if isinstance(h, dict) else h for h in history]
        return cls(
            todo_id=data['todo_id'],
            name=data['name'],
            global_id=data.get('global_id'),
            desc=data.get('desc'),
            tags=data.get('tags'),
            due_date=data.get('due_date'),
            sla_due_at=data.get('sla_due_at'),
            priority=data.get('priority'),
            language=data.get('language'),
            pinned=data.get('pinned', False),
            status=data.get('status', 'pending'),
            handle_chat=data.get('handle_chat'),
            machine_wait=data.get('machine_wait'),
            progress=data.get('progress'),
            completed_at=data.get('completed_at'),
            leader_chat=data.get('leader_chat'),
            leader_claimed_at=data.get('leader_claimed_at'),
            leader_state=data.get('leader_state'),
            history=history,
            created_at=data.get('created_at'),
            updated_at=data.get('updated_at'),
            created_at_unix=data.get('created_at_unix'),
            updated_at_unix=data.get('updated_at_unix'),
        )

    @property
    def overdue(self) -> bool:
        return is_overdue(self.sla_due_at, self.pinned, self.status, local_today())

    def to_dict(self) -> Dict:
        result = {
            'todo_id': self.todo_id,
            'name': self.name,
            'pinned': self.pinned,
            'sla_due_at': self.sla_due_at,
            'overdue': self.overdue,
            'status': self.status,
            'handle_chat': self.handle_chat,
            'machine_wait': self.machine_wait,
            'next_wakeup_at_unix': self.next_wakeup_at_unix,
            'has_pending_release_waiter': self.has_pending_release_waiter,
            'runtime': self.runtime,
        }
        if self.global_id is not None:
            result['global_id'] = self.global_id
        if self.desc is not None:
            result['desc'] = self.desc
        if self.tags is not None:
            result['tags'] = self.tags
        if self.due_date is not None:
            result['due_date'] = self.due_date
        if self.priority is not None:
            result['priority'] = self.priority
        if self.language is not None:
            result['language'] = self.language
        if self.effective_language is not None:
            result['effective_language'] = self.effective_language
        if self.language_source is not None:
            result['language_source'] = self.language_source
        if self.progress is not None:
            result['progress'] = self.progress
        if self.completed_at is not None:
            result['completed_at'] = self.completed_at
        if self.leader_chat is not None:
            result['leader_chat'] = self.leader_chat
        if self.leader_claimed_at is not None:
            result['leader_claimed_at'] = self.leader_claimed_at
        if self.leader_state is not None:
            result['leader_state'] = self.leader_state
        if self.history:
            result['history'] = [h.to_dict() for h in self.history]
        if self.created_at is not None:
            result['created_at'] = self.created_at
        if self.updated_at is not None:
            result['updated_at'] = self.updated_at
        if self.created_at_unix is not None:
            result['created_at_unix'] = self.created_at_unix
        if self.updated_at_unix is not None:
            result['updated_at_unix'] = self.updated_at_unix
        return result
