from __future__ import annotations

import asyncio
from contextlib import nullcontext
from typing import TYPE_CHECKING

import nltk

from ..infrastructure.metrics.cache import run_cache_metrics

if TYPE_CHECKING:
    from .bot import PoxBot


def _trace_span(bot: PoxBot, name: str):
    if bot.metrics is None:
        return nullcontext()

    return bot.metrics.span_async(name)


def _download_nltk_data() -> None:
    try:
        nltk.data.find('tokenizers/punkt')
        nltk.data.find('corpora/stopwords')
    except LookupError:
        nltk.download('punkt', quiet=True)
        nltk.download('stopwords', quiet=True)


async def startup(bot: PoxBot) -> None:
    async with _trace_span(bot, 'bot.startup'):
        async with _trace_span(bot, 'startup.dependencies'):
            await asyncio.to_thread(_download_nltk_data)

        async with _trace_span(bot, 'startup.counters'):
            await bot.counter_manager.load_async()

        async with _trace_span(bot, 'startup.translator'):
            try:
                await bot.tree.set_translator(bot.discord_translator)
            except TypeError:
                bot.logger.exception('Failed to set command translator')

        async with _trace_span(bot, 'startup.quake'):
            await bot.quake_manager.start()

        async with _trace_span(bot, 'startup.git_info'):
            await bot.git_info.load()

        async with _trace_span(bot, 'startup.resources'):
            await bot.resources.initialize()

        async with _trace_span(bot, 'startup.database'):
            await bot.database.connect()

        async with _trace_span(bot, 'startup.extensions'):
            await bot.load_extensions()

        async with _trace_span(bot, 'startup.commands.sync'):
            await bot.sync_commands()

        if bot.metrics is not None:
            async with _trace_span(bot, 'startup.metrics'):
                bot.metrics.start_server()

                bot.tasks.create(
                    'cache-metrics',
                    run_cache_metrics(bot),
                )

                bot.logger.info('Metrics pipeline is enabled.')
