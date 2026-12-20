import gc
from pathlib import Path
from unittest.mock import patch
from weakref import ref

import pytest

from poxbot.core.cache import (
    Cache,
    CacheManager,
    OrjsonSerializer,
    PickleSerializer,
    cache_manager,
)


def test_memory_cache() -> None:
    with Cache(ttl=120) as cache:
        cache.set('key', 'value')

        assert cache.get('key') == 'value'
        assert cache.get('missing') is None
        assert cache.get_count() == 1


def test_entry_ttl_override() -> None:
    with Cache(ttl=0) as cache:
        cache.set('permanent', 'value', ttl=None)

        assert cache.get('permanent') == 'value'
        assert cache.contains('permanent')


def test_expired_entry() -> None:
    with Cache(ttl=0) as cache:
        cache.set('key', 'value')

        assert cache.get('key') is None
        assert cache.get_count() == 0


def test_lru_eviction() -> None:
    with Cache(max_memory_entries=2) as cache:
        cache.set('first', 1)
        cache.set('second', 2)

        assert cache.get('first') == 1

        cache.set('third', 3)

        assert cache.get('first') == 1
        assert cache.get('second') is None
        assert cache.get('third') == 3


def test_disk_persistence(tmp_path: Path) -> None:
    with Cache(
        ttl=300,
        directory=tmp_path,
        namespace='persistent',
    ) as cache:
        cache.set('answer', {'value': 42})

    with Cache(
        ttl=300,
        directory=tmp_path,
        namespace='persistent',
    ) as cache:
        assert cache.get('answer') == {'value': 42}


def test_namespace_isolation(tmp_path: Path) -> None:
    with Cache(directory=tmp_path, namespace='first') as first:
        first.set('key', 'first')

    with Cache(directory=tmp_path, namespace='second') as second:
        assert second.get('key') is None


def test_temporary_directory_cleanup(tmp_path: Path) -> None:
    with Cache(
        directory=tmp_path,
        temporary=True,
        namespace='temporary',
    ) as cache:
        assert cache.directory is not None
        disk_path = cache.directory

        cache.set('key', 'value')
        assert cache.get('key') == 'value'
        assert disk_path.exists()

    assert not disk_path.exists()


def test_clear_removes_disk_entries(tmp_path: Path) -> None:
    with Cache(
        directory=tmp_path,
        namespace='clear-test',
    ) as cache:
        cache.set('first', 1)
        cache.set('second', 2)

        cache.clear()

        assert cache.get('first') is None
        assert cache.get('second') is None
        assert cache.get_count() == 0


def test_manager_counts_live_items_across_caches() -> None:
    manager = CacheManager()
    with Cache() as first, Cache() as second:
        manager.register(first)
        manager.register(first)
        manager.register(second)
        first.set('shared', 1)
        first.set('shared', 2)
        first.set('expired', 3, ttl=0)
        second.set('shared', 4)

        assert manager.get_count() == 2
        stats = {stat.cache_id: stat for stat in manager.snapshot()}
        assert set(stats) == {id(first), id(second)}
        assert stats[id(first)].memory_items == 1
        assert stats[id(first)].disk_items == 0

        first.delete('shared')
        assert manager.get_count() == 1
        second.clear()
        assert manager.get_count() == 0


@pytest.mark.parametrize('serializer', [OrjsonSerializer(), PickleSerializer()])
def test_manager_counts_disk_only_items_without_warming_memory(
    tmp_path: Path,
    serializer: OrjsonSerializer | PickleSerializer,
) -> None:
    manager = CacheManager()
    with Cache(
        directory=tmp_path,
        namespace='persistent',
        max_memory_entries=1,
        serializer=serializer,
    ) as cache:
        manager.register(cache)
        cache.set('expired', 'old', ttl=0)
        cache.set(1, 'integer')
        cache.set('1', 'string')

        (stats,) = manager.snapshot()
        assert (stats.memory_items, stats.disk_items, stats.total_items) == (1, 2, 2)
        assert cache.get_count() == 1

    with Cache(
        directory=tmp_path,
        namespace='persistent',
        serializer=serializer,
    ) as reopened:
        manager.register(reopened)
        (stats,) = manager.snapshot()
        assert (stats.memory_items, stats.disk_items, stats.total_items) == (0, 2, 2)
        assert stats.namespace == 'persistent'
        assert stats.directory == reopened.directory
        assert reopened.get_count() == 0
        reopened.delete(1)
        assert manager.get_count() == 1
        reopened.clear()
        assert manager.get_count() == 0


def test_default_manager_tracks_cache_lifetime() -> None:
    cache = Cache()
    cache_id = id(cache)
    try:
        assert cache_id in {stat.cache_id for stat in cache_manager.snapshot()}
        cache.close()
        assert cache_id not in {stat.cache_id for stat in cache_manager.snapshot()}
    finally:
        cache.close()


def test_manager_does_not_keep_caches_alive() -> None:
    manager = CacheManager()
    cache = Cache()
    cache.set('key', 'value')
    manager.register(cache)
    reference = ref(cache)
    del cache
    gc.collect()

    assert reference() is None
    assert manager.snapshot() == ()


def test_manager_excludes_closed_caches() -> None:
    manager = CacheManager()
    with Cache() as cache:
        manager.register(cache)
        cache.set('key', 'value')
        assert manager.get_count() == 1

    assert cache.inspect() is None
    assert manager.snapshot() == ()


def test_disk_inspection_reports_read_errors(tmp_path: Path) -> None:
    with Cache(directory=tmp_path) as cache:
        cache.set('key', 'value')
        with (
            patch.object(Path, 'read_bytes', side_effect=PermissionError('unreadable')),
            pytest.raises(PermissionError, match='unreadable'),
        ):
            cache.inspect()


def test_manager_excludes_entries_after_ttl_elapses(tmp_path: Path) -> None:
    manager = CacheManager()
    with Cache(directory=tmp_path) as cache:
        manager.register(cache)
        with patch('time.time', return_value=100):
            cache.set('key', 'value', ttl=5)
            assert manager.get_count() == 1
        with patch('time.time', return_value=105):
            (stats,) = manager.snapshot()
            assert (stats.memory_items, stats.disk_items, stats.total_items) == (
                0,
                0,
                0,
            )


def test_disk_inspection_ignores_corrupt_records(tmp_path: Path) -> None:
    with Cache(directory=tmp_path) as cache:
        cache.set('valid', 'value')
        assert cache.directory is not None
        corrupt_path = cache.directory / 'corrupt.cache'
        corrupt_path.write_bytes(b'not a cache record')

        stats = cache.inspect()
        assert stats is not None
        assert stats.disk_items == 1
        assert stats.total_items == 1
        assert not corrupt_path.exists()


def test_fifo_eviction() -> None:
    with Cache(
        max_memory_entries=2,
        eviction_policy='fifo',
    ) as cache:
        cache.set('first', 1)
        cache.set('second', 2)

        # Accessing the first entry must not refresh its FIFO position.
        assert cache.get('first') == 1

        cache.set('third', 3)

        assert cache.get('first') is None
        assert cache.get('second') == 2
        assert cache.get('third') == 3


def test_fifo_update_preserves_insertion_order() -> None:
    with Cache(
        max_memory_entries=2,
        eviction_policy='fifo',
    ) as cache:
        cache.set('first', 1)
        cache.set('second', 2)

        # Updating an entry must not make it newer.
        cache.set('first', 10)

        cache.set('third', 3)

        assert cache.get('first') is None
        assert cache.get('second') == 2
        assert cache.get('third') == 3


def test_set_if_absent() -> None:
    with Cache() as cache:
        assert cache.set_if_absent('key', 'first')
        assert not cache.set_if_absent('key', 'second')

        assert cache.get('key') == 'first'


def test_set_if_absent_replaces_expired_entry() -> None:
    with Cache() as cache:
        cache.set('key', 'expired', ttl=0)

        assert cache.set_if_absent('key', 'new')
        assert cache.get('key') == 'new'


def test_snapshot_items_includes_disk_entries(tmp_path: Path) -> None:
    with Cache(
        directory=tmp_path,
        namespace='snapshot-test',
        max_memory_entries=1,
    ) as cache:
        cache.set('first', 1)
        cache.set('second', 2)

        items = dict(cache.snapshot_items())

        assert items == {
            'first': 1,
            'second': 2,
        }
