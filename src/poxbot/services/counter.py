from __future__ import annotations

import asyncio
from contextlib import nullcontext, suppress
from typing import TYPE_CHECKING, Any

from discord import Guild
from discord.ext import tasks

from ..infrastructure.logger.setup import get_logger
from ..persistence.database.metrics import MetricsDatabase
from ..shared.enums import ObjectType

if TYPE_CHECKING:
    from ..application.bot import PoxBot


class CounterManager:
    def __init__(self, bot: 'PoxBot'):
        self.logger = get_logger(
            __name__,
            prefix='CounterManager',
            display_name='CounterManager',
        )
        self.bot = bot

        self._counters: dict[str, int] = {}
        self._lock = asyncio.Lock()

    def increment(self, name: str, amount: int = 1) -> None:
        if name not in self._counters:
            self._counters[name] = 0
        self._counters[name] += amount

    @staticmethod
    def _key(event: str, target: Any) -> str:
        kind, target_id = MetricsDatabase._resolve_target(target)
        if event == 'messages' and kind == ObjectType.GUILD:
            return f'messages:{target_id}'
        if event == 'interactions' and isinstance(target, (int, str)):
            return f'interactions:{target_id}'
        return f'{event}:{kind.name.lower()}:{target_id}'

    def increment_interaction(self, target: Any, amount: int = 1) -> None:
        self.increment(self._key('interactions', target), amount)

    def increment_channel_message(self, channel: Any, amount: int = 1) -> None:
        self.increment(self._key('messages', channel), amount)

    def increment_guild(self, guild: Guild, amount: int = 1) -> None:
        key = f'messages:{guild.id}'
        self.increment(key, amount)

    def get_guild_count(self, guild: Guild) -> int:
        key = f'messages:{guild.id}'
        return self._counters.get(key, 0)

    def get_interaction_count(self, target_id_or_obj: Any) -> int:
        return self.get_count(self._key('interactions', target_id_or_obj))

    def get_count(self, name: str) -> int:
        return self._counters.get(name, 0)

    @tasks.loop(seconds=15.0)
    async def db_sync_loop(self) -> None:
        try:
            await self.sync_to_database()
        except Exception:
            self.logger.exception('Counter flush failed. Retrying next cycle.')

    @db_sync_loop.before_loop
    async def before_db_sync_loop(self) -> None:
        await self.bot.wait_until_ready()

    async def sync_to_database(self) -> None:
        metrics_db = self.bot.database.metrics

        if metrics_db is None or not self._counters:
            return

        telemetry = getattr(self.bot, 'metrics', None)

        flush_context = (
            telemetry.span_async('counter.flush')
            if telemetry is not None
            else nullcontext()
        )

        async with flush_context as flush_span, self._lock:
            snapshot = self._counters.copy()

            if not snapshot:
                return

            aggregation_context = (
                telemetry.span('counter.aggregate')
                if telemetry is not None
                else nullcontext()
            )

            counts: dict[
                tuple[ObjectType, str],
                tuple[int, int],
            ] = {}

            with aggregation_context as aggregation_span:
                for key, amount in snapshot.items():
                    event, sep, suffix = key.partition(':')

                    if (
                        not sep
                        or event not in ('interactions', 'messages')
                        or amount <= 0
                    ):
                        continue

                    category, typed, target = suffix.partition(':')

                    kind = (
                        ObjectType.GUILD if event == 'messages' else ObjectType.UNKNOWN
                    )

                    if typed and category.upper() in ObjectType.__members__:
                        kind = ObjectType[category.upper()]
                    else:
                        target = suffix

                    identity = (kind, target)
                    messages, interactions = counts.get(
                        identity,
                        (0, 0),
                    )

                    if event == 'messages':
                        messages += amount
                    else:
                        interactions += amount

                    counts[identity] = messages, interactions

                if aggregation_span is not None:
                    aggregation_span.set_attribute(
                        'poxbot.counter.target_count',
                        len(counts),
                    )

                    aggregation_span.set_attribute(
                        'poxbot.counter.event_count',
                        sum(snapshot.values()),
                    )

            if flush_span is not None:
                flush_span.set_attribute(
                    'poxbot.counter.pending_keys',
                    len(snapshot),
                )

                flush_span.set_attribute(
                    'poxbot.counter.target_count',
                    len(counts),
                )

            if counts:
                persist_context = (
                    telemetry.span_async(
                        'counter.persist',
                        **{
                            'poxbot.counter.target_count': len(counts),
                        },
                    )
                    if telemetry is not None
                    else nullcontext()
                )

                async with persist_context:
                    await metrics_db.increment_many(counts)

            # Acknowledge only after successful persistence.
            # New events stay pending.
            for key, amount in snapshot.items():
                self._counters[key] -= amount

                if not self._counters[key]:
                    del self._counters[key]

            if flush_span is not None:
                flush_span.set_attribute(
                    'poxbot.counter.flushed_keys',
                    len(snapshot),
                )

                flush_span.set_attribute(
                    'poxbot.counter.remaining_keys',
                    len(self._counters),
                )

    async def load_async(self) -> None:
        if not self.db_sync_loop.is_running():
            self.db_sync_loop.start()

    async def save_async(self) -> None:
        if self.db_sync_loop.is_running():
            async with self._lock:
                self.db_sync_loop.cancel()
            task = self.db_sync_loop.get_task()
            if task is not None:
                with suppress(asyncio.CancelledError):
                    await task

        await self.sync_to_database()
