from __future__ import annotations

from contextlib import nullcontext
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .bot import PoxBot


async def shutdown(bot: PoxBot) -> None:
    operations = (
        ('tasks', bot.tasks.cancel_all),
        ('counters', bot.counter_manager.save_async),
        ('database', bot.database.close),
        ('resources', bot.resources.close),
        ('quake_manager', bot.quake_manager.close),
    )

    def trace_span(name: str):
        if bot.metrics is None:
            return nullcontext()

        return bot.metrics.span_async(name)

    async with trace_span('bot.shutdown'):
        errors: list[Exception] = []

        for name, operation in operations:
            try:
                async with trace_span(f'shutdown.{name}'):
                    await operation()

            except Exception as error:
                bot.logger.exception(
                    'Failed to close %s during application shutdown.',
                    name,
                )
                errors.append(error)

        if errors:
            raise ExceptionGroup(
                'One or more application shutdown operations failed.',
                errors,
            )
