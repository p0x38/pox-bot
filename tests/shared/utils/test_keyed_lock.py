import asyncio

import pytest

from poxbot.shared.utils.keyed_lock import KeyedLockPool


@pytest.mark.asyncio
async def test_same_key_is_serialized_and_entry_is_removed() -> None:
    locks: KeyedLockPool[int] = KeyedLockPool()
    first_entered = asyncio.Event()
    release_first = asyncio.Event()
    second_entered = asyncio.Event()

    async def first() -> None:
        async with locks.hold(42):
            first_entered.set()
            await release_first.wait()

    async def second() -> None:
        async with locks.hold(42):
            second_entered.set()

    first_task = asyncio.create_task(first())
    await first_entered.wait()
    second_task = asyncio.create_task(second())
    await asyncio.sleep(0)

    assert not second_entered.is_set()
    assert locks.size == 1

    release_first.set()
    await asyncio.gather(first_task, second_task)

    assert second_entered.is_set()
    assert locks.size == 0


@pytest.mark.asyncio
async def test_cancelled_waiter_does_not_remove_lock_in_use() -> None:
    locks: KeyedLockPool[str] = KeyedLockPool()

    async with locks.hold('guild'):
        waiter = asyncio.create_task(_wait_for_lock(locks, 'guild'))
        await asyncio.sleep(0)

        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter

        assert locks.is_active('guild')
        assert locks.size == 1

    assert not locks.is_active('guild')
    assert locks.size == 0


async def _wait_for_lock(locks: KeyedLockPool[str], key: str) -> None:
    async with locks.hold(key):
        pass
