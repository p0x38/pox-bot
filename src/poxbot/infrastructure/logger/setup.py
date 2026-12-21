import asyncio
import logging
from contextlib import ExitStack, closing
from logging import getLogger
from logging.handlers import QueueListener
from queue import Full, Queue

from textual.widgets import RichLog

from ...config.schema import BotSettings
from .adapters import PrefixAdapter
from .handlers import (
    ContextQueueHandler,
    create_console_handler,
    create_file_handler,
    create_loki_handler,
)

_configured = False
_resources = ExitStack()


class BoundedHandler(ContextQueueHandler):
    """Prevent excessive memory consumption during logging spikes."""

    def __init__(self, queue: Queue[logging.LogRecord]) -> None:
        super().__init__(queue)

        self._queue = queue
        self.dropped = 0
        self.accepting = True

    def enqueue(self, record: logging.LogRecord) -> None:
        if not self.accepting or self._queue.qsize() >= self._queue.maxsize - 1:
            self.dropped += 1
            return

        try:
            self.queue.put_nowait(record)
        except Full:
            self.dropped += 1

    def detach(self) -> None:
        getLogger().removeHandler(self)

        self.acquire()
        try:
            self.accepting = False
        finally:
            self.release()


def _start_listener(
    stack: ExitStack,
    handlers: list[logging.Handler],
    level: int,
    capacity: int,
) -> None:
    if not handlers:
        return

    queue: Queue[logging.LogRecord] = Queue(
        maxsize=capacity + 1,
    )

    producer = BoundedHandler(queue)
    producer.setLevel(level)
    stack.callback(producer.close)

    listener = QueueListener(
        queue,
        *handlers,
        respect_handler_level=True,
    )

    listener.start()
    stack.callback(listener.stop)

    getLogger().addHandler(producer)
    stack.callback(producer.detach)


def configure_logging(
    settings: BotSettings,
    *,
    log_widget: RichLog | None = None,
) -> None:
    global _configured  # ruff: ignore[global-statement]

    logging.getLogger('urllib3').setLevel(logging.INFO)
    logging.getLogger('requests').setLevel(logging.INFO)
    logging.getLogger('logging_loki').setLevel(logging.INFO)
    logging.getLogger('discord').setLevel(logging.INFO)
    logging.getLogger('filelock').setLevel(logging.WARNING)
    logging.getLogger('matplotlib').setLevel(logging.WARNING)

    if _configured:
        return

    config = settings.logger
    level = getattr(logging, config.level.upper(), logging.INFO)

    root = getLogger()
    root.setLevel(level)

    for existing_handler in tuple(root.handlers):
        root.removeHandler(existing_handler)
        existing_handler.close()

    sinks: list[logging.Handler] = []

    with ExitStack() as stack:
        if config.enabled and config.console_logging.enabled:
            loop = asyncio.get_running_loop() if log_widget is not None else None

            console = create_console_handler(
                level,
                settings,
                log_widget=log_widget,
                loop=loop,
            )

            sinks.append(stack.enter_context(closing(console)))

        if config.enabled:
            file_handler = create_file_handler(level, settings)

            if file_handler is not None:
                sinks.append(
                    stack.enter_context(closing(file_handler)),
                )

        loki = create_loki_handler(level, settings)

        if loki is not None:
            stack.enter_context(closing(loki))

            _start_listener(
                stack,
                [loki],
                level,
                capacity=500,
            )

        _start_listener(
            stack,
            sinks,
            level,
            capacity=5000,
        )

        _resources.enter_context(stack.pop_all())

    _configured = True


def shutdown_logging() -> None:
    """Drain the logging queue and close all logging resources."""
    global _configured  # ruff: ignore[global-statement]

    try:
        _resources.close()
    finally:
        _configured = False


def get_logger(
    name: str,
    *,
    prefix: str | None = None,
    extension: str | None = None,
    display_name: str | None = None,
):
    extra = {
        'prefix': prefix,
        'extension': extension,
        'display_name': display_name,
    }
    return PrefixAdapter(getLogger(name), extra)
