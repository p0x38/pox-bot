from collections import OrderedDict
from threading import RLock

from ..entry import CacheEntry
from ..protocols import CacheKey, EvictionPolicy


class MemoryBackend:
    def __init__(
        self,
        max_entries: int = 1024,
        eviction_policy: EvictionPolicy = 'lru',
    ) -> None:
        if max_entries < 1:
            raise ValueError('max_entries must be positive')

        if eviction_policy not in ('lru', 'fifo'):
            raise ValueError('eviction_policy must be lru or fifo')

        self._max_entries = max_entries
        self._eviction_policy = eviction_policy
        self._entries: OrderedDict[CacheKey, CacheEntry] = OrderedDict()
        self._lock = RLock()

    def get_entry(self, key: CacheKey) -> CacheEntry | None:
        with self._lock:
            entry = self._entries.get(key)

            if entry is not None and self._eviction_policy == 'lru':
                self._entries.move_to_end(key)

            return entry

    def set_entry(self, key: CacheKey, entry: CacheEntry) -> None:
        with self._lock:
            is_new = key not in self._entries
            self._entries[key] = entry

            if self._eviction_policy == 'lru' or is_new:
                self._entries.move_to_end(key)

            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def delete(self, key: CacheKey) -> None:
        with self._lock:
            self._entries.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def snapshot(self) -> list[tuple[CacheKey, CacheEntry]]:
        with self._lock:
            return list(self._entries.items())

    def live_count(self) -> int:
        with self._lock:
            expired = [
                key for key, entry in self._entries.items() if entry.is_expired()
            ]

            for key in expired:
                del self._entries[key]

            return len(self._entries)

    def peek(self, *, rear: bool) -> CacheEntry | None:
        with self._lock:
            while self._entries:
                key = (
                    next(reversed(self._entries)) if rear else next(iter(self._entries))
                )

                entry = self._entries[key]

                if not entry.is_expired():
                    return entry

                del self._entries[key]

            return None
