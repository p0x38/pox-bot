from __future__ import annotations

from faulthandler import is_enabled
import math
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from threading import RLock
from typing import TypeVar, cast

from .backends.disk import DiskBackend
from .backends.memory import MemoryBackend
from .entry import CacheEntry
from .protocols import CacheBackend, CacheKey, EvictionPolicy, Serializer
from .registry import CacheStats, cache_manager
from .serializers import OrjsonSerializer

T = TypeVar('T')


class _DefaultTTL:
    __slots__ = ()


_DEFAULT_TTL = _DefaultTTL()


class Cache:
    def __init__(
        self,
        ttl: float | None = None,
        *,
        directory: str | Path | None = None,
        temporary: bool = False,
        namespace: str = 'default',
        max_memory_entries: int = 1024,
        eviction_policy: EvictionPolicy = 'lru',
        serializer: Serializer | None = None,
    ) -> None:
        self._validate_ttl(ttl)

        if not namespace.strip():
            raise ValueError('namespace must not be empty')

        self.ttl = ttl
        self.namespace = namespace
        self._memory = MemoryBackend(
            max_memory_entries,
            eviction_policy=eviction_policy,
        )
        self._disk: CacheBackend | None = None
        self._lock = RLock()
        self._closed = False

        self._temporary_directory: tempfile.TemporaryDirectory[str] | None = None
        self.directory: Path | None = None

        root: Path | None

        if temporary:
            parent = Path(directory) if directory is not None else None

            if parent is not None:
                parent.mkdir(parents=True, exist_ok=True)

            self._temporary_directory = tempfile.TemporaryDirectory(
                prefix='poxbot-cache-',
                dir=parent,
            )
            root = Path(self._temporary_directory.name)

        elif directory is not None:
            root = Path(directory)

        else:
            root = None

        if root is not None:
            disk = DiskBackend(
                directory=root,
                namespace=namespace,
                serializer=serializer or OrjsonSerializer(),
            )
            self._disk = disk
            self.directory = disk.directory

        cache_manager.register(self)

    @staticmethod
    def _validate_ttl(ttl: float | None) -> None:
        if ttl is not None and (
            isinstance(ttl, bool)
            or not isinstance(ttl, (int, float))
            or not math.isfinite(ttl)
            or ttl < 0
        ):
            raise ValueError('ttl must be finite and non-negative')

    @staticmethod
    def _validate_key(key: CacheKey) -> None:
        if type(key) not in (str, int):
            raise TypeError('Cache keys must be strings or integers')

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError('Cache is closed')

    def _delete_unlocked(self, key: CacheKey) -> None:
        self._memory.delete(key)

        if self._disk is not None:
            self._disk.delete(key)

    def _get_entry_unlocked(
        self,
        key: CacheKey,
    ) -> CacheEntry | None:
        entry = self._memory.get_entry(key)

        if entry is not None:
            if not entry.is_expired():
                return entry

            self._memory.delete(key)

        if self._disk is None:
            return None

        entry = self._disk.get_entry(key)

        if entry is None:
            return None

        if entry.is_expired():
            self._disk.delete(key)
            return None

        self._memory.set_entry(key, entry)
        return entry

    def get(
        self,
        key: CacheKey,
        default: T | None = None,
    ) -> T | None:
        self._validate_key(key)

        with self._lock:
            self._ensure_open()
            entry = self._get_entry_unlocked(key)

            if entry is None:
                return default

            return cast(T, entry.value)

    def set(
        self,
        key: CacheKey,
        value: object,
        priority: int = 0,
        *,
        ttl: float | _DefaultTTL | None = _DEFAULT_TTL,
    ) -> None:
        self._validate_key(key)

        effective_ttl = self.ttl if isinstance(ttl, _DefaultTTL) else ttl
        self._validate_ttl(effective_ttl)

        if isinstance(priority, bool) or not isinstance(priority, int):
            raise ValueError('priority must be an integer')

        stored_at = time.time()
        entry = CacheEntry(
            value=value,
            stored_at=stored_at,
            expires_at=(
                stored_at + effective_ttl if effective_ttl is not None else None
            ),
            priority=priority,
        )

        with self._lock:
            self._ensure_open()

            if self._disk is not None:
                self._disk.set_entry(key, entry)

            self._memory.set_entry(key, entry)

    def set_if_absent(
        self,
        key: CacheKey,
        value: object,
        priority: int = 0,
        *,
        ttl: float | _DefaultTTL | None = _DEFAULT_TTL,
    ) -> bool:
        """Insert an entry only when no live entry exists.
        
        Returns:
            True if the entry was inserted, otherwise False.
        """
        self._validate_key(key)

        effective_ttl = self.ttl if isinstance(ttl, _DefaultTTL) else ttl
        self._validate_ttl(effective_ttl)

        if isinstance(priority, bool) or not isinstance(priority, int):
            raise ValueError('priority must be an integer')

        stored_at = time.time()

        entry = CacheEntry(
            value=value,
            stored_at=stored_at,
            expires_at=(
                stored_at + effective_ttl
                if effective_ttl is not None
                else None
            ),
            priority=priority,
        )

        with self._lock:
            self._ensure_open()

            if self._get_entry_unlocked(key) is not None:
                return False

            if self._disk is not None:
                self._disk.set_entry(key, entry)

            self._memory.set_entry(key, entry)

            return True

    def get_or_set(
        self,
        key: CacheKey,
        factory: Callable[[], T],
        *,
        ttl: float | _DefaultTTL | None = _DEFAULT_TTL,
    ) -> T:
        self._validate_key(key)

        with self._lock:
            self._ensure_open()
            entry = self._get_entry_unlocked(key)

            if entry is not None:
                return cast(T, entry.value)

        value = factory()
        self.set(key, value, ttl=ttl)
        return value

    def contains(self, key: CacheKey) -> bool:
        self._validate_key(key)

        with self._lock:
            self._ensure_open()
            return self._get_entry_unlocked(key) is not None

    def delete(self, key: CacheKey) -> None:
        self._validate_key(key)

        with self._lock:
            self._ensure_open()
            self._delete_unlocked(key)

    def clear(self) -> None:
        with self._lock:
            self._ensure_open()
            self._memory.clear()

            if self._disk is not None:
                self._disk.clear()

    def get_cached_time_by_key(
        self,
        key: CacheKey,
    ) -> float | None:
        self._validate_key(key)

        with self._lock:
            self._ensure_open()
            entry = self._get_entry_unlocked(key)
            return entry.stored_at if entry is not None else None

    def get_priority_by_key(self, key: CacheKey) -> int:
        self._validate_key(key)

        with self._lock:
            self._ensure_open()
            entry = self._get_entry_unlocked(key)
            return entry.priority if entry is not None else -1

    def get_all(self) -> dict[CacheKey, dict[str, object]]:
        with self._lock:
            self._ensure_open()
            result: dict[CacheKey, dict[str, object]] = {}

            for key, entry in self._memory.snapshot():
                if entry.is_expired():
                    self._memory.delete(key)
                    continue

                result[key] = self._describe(entry)
            return result

    def snapshot_items(self) -> tuple[tuple[CacheKey, object], ...]:
        """Return a snapshot of all live entries across both cache tiers."""
        with self._lock:
            self._ensure_open()

            values: dict[CacheKey, object] = {}

            for key, entry in self._memory.snapshot():
                if entry.is_expired():
                    self._memory.delete(key)
                    continue

                values[key] = entry.value

            if self._disk is not None:
                for key in self._disk.live_keys():
                    if key in values:
                        continue

                    entry = self._disk.get_entry(key)

                    if entry is None or entry.is_expired():
                        continue

                    values[key] = entry.value

            return tuple(values.items())

    @staticmethod
    def _describe(entry: CacheEntry) -> dict[str, object]:
        return {
            'value': entry.value,
            'time': entry.stored_at,
            'priority': entry.priority,
        }

    def get_count(self) -> int:
        with self._lock:
            self._ensure_open()
            return self._memory.live_count()

    def inspect(self) -> CacheStats | None:
        """Count live keys across both tiers, or return None after closing."""
        with self._lock:
            if self._closed:
                return None

            self._memory.live_count()
            memory_keys = {key for key, _ in self._memory.snapshot()}
            disk_keys = self._disk.live_keys() if self._disk is not None else set()
            return CacheStats(
                cache_id=id(self),
                namespace=self.namespace,
                directory=self.directory,
                memory_items=len(memory_keys),
                disk_items=len(disk_keys),
                total_items=len(memory_keys | disk_keys),
            )

    def _peek(self, *, rear: bool) -> dict[str, object] | None:
        with self._lock:
            self._ensure_open()
            entry = self._memory.peek(rear=rear)
            return self._describe(entry) if entry is not None else None

    def get_front(self) -> dict[str, object] | None:
        return self._peek(rear=False)

    def get_rear(self) -> dict[str, object] | None:
        return self._peek(rear=True)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return

            self._closed = True
            cache_manager.unregister(self)
            self._memory.clear()

            if self._temporary_directory is not None:
                self._temporary_directory.cleanup()

    def __enter__(self) -> 'Cache':
        self._ensure_open()
        return self

    def __exit__(self, *args: object) -> None:
        self.close()
