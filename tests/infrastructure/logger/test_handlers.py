import logging
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from rich.logging import RichHandler

from poxbot.config.schema import BotSettings
from poxbot.infrastructure.logger.formatters import JSONFormatter, RichFormatter
from poxbot.infrastructure.logger.handlers import (
    ResilientLokiHandler,
    create_console_handler,
    create_file_handler,
)


@pytest.mark.parametrize(
    ('output_format', 'handler_type', 'formatter_type'),
    [
        ('rich', RichHandler, RichFormatter),
        ('plain', logging.StreamHandler, logging.Formatter),
        ('json', logging.StreamHandler, JSONFormatter),
    ],
)
def test_create_console_handler_formats(
    output_format: str,
    handler_type: type[logging.Handler],
    formatter_type: type[logging.Formatter],
) -> None:
    settings = BotSettings.model_validate(
        {
            'logger': {
                'console_logging': {
                    'POXBOT_LOG_CONSOLE_FORMAT': output_format,
                },
            },
        },
    )

    handler = create_console_handler(logging.INFO, settings)

    assert isinstance(handler, handler_type)
    assert type(handler.formatter) is formatter_type
    assert handler.level == logging.INFO

    handler.close()


@pytest.mark.parametrize(
    ('output_format', 'formatter_type'),
    [
        ('plain', logging.Formatter),
        ('json', JSONFormatter),
    ],
)
def test_create_file_handler_formats(
    tmp_path: Path,
    output_format: str,
    formatter_type: type[logging.Formatter],
) -> None:
    settings = BotSettings.model_validate(
        {
            'logger': {
                'file_logging': {
                    'enabled': True,
                    'directory': str(tmp_path),
                    'POXBOT_LOG_FILE_FORMAT': output_format,
                },
            },
        },
    )

    handler = create_file_handler(logging.INFO, settings)

    assert handler is not None
    assert type(handler.formatter) is formatter_type
    assert handler.level == logging.INFO

    handler.close()


def test_create_console_handler_configures_soft_wrap() -> None:
    settings = BotSettings.model_validate(
        {
            'logger': {
                'console_logging': {
                    'POXBOT_LOG_CONSOLE_FORMAT': 'rich',
                    'POXBOT_LOG_CONSOLE_SOFT_WRAP': True,
                },
            },
        },
    )

    handler = create_console_handler(logging.INFO, settings)

    assert isinstance(handler, RichHandler)
    assert handler.console.soft_wrap is True

    handler.close()


def test_loki_handler_uses_timeout_and_backoff() -> None:
    handler = ResilientLokiHandler(
        url='http://127.0.0.1:3100/loki/api/v1/push',
        tags={'application': 'test'},
        version='1',
    )

    emitter = MagicMock()
    emitter.url = 'http://127.0.0.1:3100/loki/api/v1/push'
    emitter.success_response_code = 204
    emitter.build_payload.return_value = {'streams': []}

    response = MagicMock()
    response.status_code = 500

    emitter.session.post.return_value = response

    handler.emitter = emitter
    handler.setFormatter(
        logging.Formatter('%(message)s'),
    )

    record = logging.makeLogRecord(
        {
            'name': 'test',
            'levelno': logging.ERROR,
            'levelname': 'ERROR',
            'msg': 'Test Loki failure',
            'args': (),
        }
    )

    with patch(
        'poxbot.infrastructure.logger.handlers.monotonic',
        side_effect=(100.0, 100.5),
    ):
        handler.emit(record)
        handler.emit(record)

    emitter.session.post.assert_called_once_with(
        emitter.url,
        json={'streams': []},
        timeout=(3.05, 5.0),
    )

    assert handler.dropped_records == 1

    response.close.assert_called_once()

    handler.close()
