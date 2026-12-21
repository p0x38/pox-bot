from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Hashable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field


@dataclass(slots=True)
class _LockEntry:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    users: int = 0


class KeyedLockPool[KeyT: Hashable]:
    """Maintain one shared lock per key and remove unused entries.

    The reference count includes both the task holding the lock and tasks
    waiting for it. Cancellation while waiting is handled by the cleanup
    path, preventing entries from being removed prematurely.

    This pool is intended for use within a single asyncio event loop.
    """

    def __init__(self) -> None:
        self._entries: dict[KeyT, _LockEntry] = {}

    @asynccontextmanager
    async def hold(self, key: KeyT) -> AsyncGenerator[None, None]:
        entry = self._entries.get(key)

        if entry is None:
            entry = _LockEntry()
            self._entries[key] = entry

        entry.users += 1

        acquired = False

        try:
            await entry.lock.acquire()
            acquired = True
            yield
        finally:
            if acquired:
                entry.lock.release()

            entry.users -= 1

            if (
                entry.users == 0
                and not entry.lock.locked()
                and self._entries.get(key) is entry
            ):
                del self._entries[key]

    def is_active(self, key: KeyT) -> bool:
        """Return whether a task holds or is waiting for this key's lock."""
        return key in self._entries

    @property
    def size(self) -> int:
        """Number of currently active keys, including keys with waiting tasks."""
        return len(self._entries)
