import contextlib
import gc
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from threading import RLock
from time import perf_counter

from discord.ext import commands, tasks

from ....application.bot import PoxBot
from ....infrastructure.logger import get_logger


@dataclass(frozen=True, slots=True)
class GCEvent:
    generation: int
    duration_seconds: float
    collected: int
    uncollectable: int


class MemoryManagerCog(commands.Cog):
    EVENT_BUFFER_SIZE = 512
    FLUSH_INTERVAL_SECONDS = 15.0
    SLOW_COLLECTION_SECONDS = 0.1
    SEVERE_COLLECTION_SECONDS = 1.0

    def __init__(self, bot: PoxBot) -> None:
        self.bot = bot

        self.logger = get_logger(
            __name__,
            prefix='MemoryManager',
            extension='memory_manager',
            display_name='MemoryManagerCog',
        )
        self._lock = RLock()
        self._start_times: dict[int, float] = {}
        self._events: deque[GCEvent] = deque(
            maxlen=self.EVENT_BUFFER_SIZE,
        )

        self._dropped_events = 0
        self._dropped_events_total = 0
        self._callback_registered = False

        self._gc_callback: Callable[[str, dict[str, int]], None] = self._on_gc

    async def cog_load(self) -> None:
        if self._gc_callback not in gc.callbacks:
            gc.callbacks.append(self._gc_callback)
            self._callback_registered = True

        self.flush_gc_events.start()

        self.logger.info(
            'Garbage collection monitoring started.',
        )

    async def cog_unload(self) -> None:
        self.flush_gc_events.cancel()

        if self._callback_registered:
            with contextlib.suppress(ValueError):
                gc.callbacks.remove(self._gc_callback)

            self._callback_registered = False

        self._flush_gc_events()

        self.logger.info(
            'Garbage collection monitoring stopped.',
        )

    def _on_gc(
        self,
        phase: str,
        info: dict[str, int],
    ) -> None:
        generation = info.get('generation', -1)
        now = perf_counter()

        with self._lock:
            if phase == 'start':
                self._start_times[generation] = now
                return

            if phase != 'stop':
                return

            started = self._start_times.pop(generation, None)

            if started is None:
                return

            if len(self._events) == self.EVENT_BUFFER_SIZE:
                self._dropped_events += 1
                self._dropped_events_total += 1

            self._events.append(
                GCEvent(
                    generation=generation,
                    duration_seconds=max(0.0, now - started),
                    collected=info.get('collected', 0),
                    uncollectable=info.get('uncollectable', 0),
                ),
            )

    def _flush_gc_events(self) -> None:
        with self._lock:
            events = tuple(self._events)
            self._events.clear()

            dropped = self._dropped_events
            self._dropped_events = 0

            dropped_total = self._dropped_events_total

        metrics = self.bot.metrics

        if metrics is not None:
            try:
                for event in events:
                    labels = {
                        'generation': str(event.generation),
                    }

                    metrics.increment_counter(
                        name='poxbot_gc_collections_total',
                        description='Total number of Python garbage collection cycles.',
                        amount=1,
                        labels=labels,
                    )

                    metrics.record_histogram(
                        name='poxbot_gc_duration_seconds',
                        description='Duration of Python garbage collection cycles.',
                        value=event.duration_seconds,
                        labels=labels,
                    )

                    if event.collected:
                        metrics.increment_counter(
                            name='poxbot_gc_objects_collected_total',
                            description=(
                                'Total number of objects collected by Python GC.'
                            ),
                            amount=event.collected,
                            labels=labels,
                        )

                    if event.uncollectable:
                        metrics.increment_counter(
                            name='poxbot_gc_uncollectable_total',
                            description='Total number of uncollectable Python objects.',
                            amount=event.uncollectable,
                            labels=labels,
                        )

                metrics.set_gauge(
                    name='poxbot_gc_monitor_dropped_events',
                    description=(
                        'Total GC monitoring events droppedbecause the buffer was full.'
                    ),
                    value=dropped_total,
                )

                if dropped:
                    metrics.increment_counter(
                        name='poxbot_gc_monitor_events_dropped_total',
                        description='Number of GC monitoring events dropped.',
                        amount=dropped,
                    )

            except Exception:
                self.logger.exception(
                    'Failed to export garbage collection metrics.',
                )

        for event in events:
            if event.duration_seconds < self.SLOW_COLLECTION_SECONDS:
                continue

            log = (
                self.logger.error
                if event.duration_seconds >= self.SEVERE_COLLECTION_SECONDS
                else self.logger.warning
            )

            log(
                (
                    'Slow garbage collection: '
                    'generation=%d duration=%.3f ms '
                    'collected=%d uncollectable=%d'
                ),
                event.generation,
                event.duration_seconds * 1000,
                event.collected,
                event.uncollectable,
            )

    @tasks.loop(seconds=FLUSH_INTERVAL_SECONDS)
    async def flush_gc_events(self) -> None:
        self._flush_gc_events()


async def setup(bot: PoxBot) -> None:
    await bot.add_cog(MemoryManagerCog(bot))
