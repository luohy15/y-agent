"""Process-local LRU cache for chat snapshot messages (todo 5116).

The cache holds the serialized `messages` JSON bytes of the chat snapshot
response, bounded to 64 MiB per process with no single entry over 4 MiB. It
also keeps the small metadata needed to serve a hit without reading the
`chat.json_content` TOAST column again: a Chat DTO with only user-message
identity/timestamp stubs (enough for the resume gate's legacy message floor),
and the reference candidate keys extracted from the same payload.

Every lookup validates the row version (`updated_at`, `updated_at_unix`,
`xmin`) supplied by the caller; a changed or deleted row misses. `detail`,
the resume gate and reference existence are recomputed from fresh data on
every request, never cached here.
"""

from collections import OrderedDict
from dataclasses import dataclass
from threading import Lock
from typing import Optional, Tuple

MAX_CACHE_BYTES = 64 * 1024 * 1024
MAX_ENTRY_BYTES = 4 * 1024 * 1024


@dataclass(frozen=True)
class SnapshotCacheEntry:
    version: tuple
    messages_bytes: bytes
    reference_keys: Optional[Tuple[str, ...]]
    chat: object


class ChatSnapshotCache:
    def __init__(self, *, max_bytes: int = MAX_CACHE_BYTES, max_entry_bytes: int = MAX_ENTRY_BYTES):
        self.max_bytes = max_bytes
        self.max_entry_bytes = max_entry_bytes
        self._entries: "OrderedDict[tuple, SnapshotCacheEntry]" = OrderedDict()
        self._bytes = 0
        self._lock = Lock()

    @property
    def total_bytes(self) -> int:
        with self._lock:
            return self._bytes

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def peek(self, key: tuple) -> Optional[SnapshotCacheEntry]:
        """Return the cached entry without validating or touching its version."""
        with self._lock:
            return self._entries.get(key)

    def get(self, key: tuple, version: tuple) -> Optional[SnapshotCacheEntry]:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if entry.version != version:
                self._drop(key)
                return None
            self._entries.move_to_end(key)
            return entry

    def put(self, key: tuple, version: tuple, messages_bytes: bytes,
            reference_keys, chat) -> bool:
        size = len(messages_bytes)
        if size > self.max_entry_bytes or size > self.max_bytes:
            with self._lock:
                self._drop(key)
            return False
        keys = None if reference_keys is None else tuple(reference_keys)
        with self._lock:
            self._drop(key)
            while self._entries and self._bytes + size > self.max_bytes:
                _old_key, old = self._entries.popitem(last=False)
                self._bytes -= len(old.messages_bytes)
            self._entries[key] = SnapshotCacheEntry(version, messages_bytes, keys, chat)
            self._bytes += size
            return True

    def set_reference_keys(self, key: tuple, reference_keys) -> None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None or entry.reference_keys is not None:
                return
            self._entries[key] = SnapshotCacheEntry(
                entry.version, entry.messages_bytes, tuple(reference_keys), entry.chat,
            )

    def invalidate_chat(self, user_id: int, chat_id: str) -> None:
        with self._lock:
            for key in [key for key in self._entries if key[0] == user_id and key[1] == chat_id]:
                self._drop(key)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._bytes = 0

    def _drop(self, key: tuple) -> None:
        old = self._entries.pop(key, None)
        if old is not None:
            self._bytes -= len(old.messages_bytes)
