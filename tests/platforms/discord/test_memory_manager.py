from unittest.mock import MagicMock, patch

import pytest

from poxbot.platforms.discord.extensions.memory_manager import (
    MemoryManagerCog,
)


def test_gc_callback_records_collection() -> None:
    cog = MemoryManagerCog(MagicMock())

    with patch(
        'poxbot.platforms.discord.extensions.memory_manager.perf_counter',
        side_effect=(10.0, 10.25),
    ):
        cog._on_gc('start', {'generation': 2})
        cog._on_gc(
            'stop',
            {
                'generation': 2,
                'collected': 42,
                'uncollectable': 1,
            },
        )

    assert len(cog._events) == 1

    event = cog._events[0]

    assert event.generation == 2
    assert event.duration_seconds == pytest.approx(0.25)
    assert event.collected == 42
    assert event.uncollectable == 1


def test_gc_callback_ignores_unmatched_stop() -> None:
    cog = MemoryManagerCog(MagicMock())

    cog._on_gc(
        'stop',
        {
            'generation': 1,
            'collected': 10,
            'uncollectable': 0,
        },
    )

    assert len(cog._events) == 0


def test_gc_buffer_is_bounded() -> None:
    cog = MemoryManagerCog(MagicMock())

    for index in range(cog.EVENT_BUFFER_SIZE + 10):
        generation = index % 3

        cog._on_gc('start', {'generation': generation})
        cog._on_gc(
            'stop',
            {
                'generation': generation,
                'collected': 1,
                'uncollectable': 0,
            },
        )

    assert len(cog._events) == cog.EVENT_BUFFER_SIZE
    assert cog._dropped_events == 10
    assert cog._dropped_events_total == 10
