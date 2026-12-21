from collections.abc import Generator
from contextlib import contextmanager
from functools import wraps
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import Span

from .context import get_extension, get_request_id

tracer = trace.get_tracer('poxbot')


@contextmanager
def start_span(
    name: str,
    **attributes: Any,
) -> Generator[Span, None, None]:
    with tracer.start_as_current_span(name) as span:
        request_id = get_request_id()
        extension = get_extension()

        if request_id is not None:
            span.set_attribute('poxbot.request.id', request_id)

        if extension is not None:
            span.set_attribute('poxbot.extension.name', extension)

        for key, value in attributes.items():
            if value is not None:
                span.set_attribute(key, value)

        yield span


def traced(name: str):
    def decorator(fn):
        @wraps(fn)
        async def wrapper(*args, **kwargs):
            with start_span(name):
                return await fn(*args, **kwargs)

        return wrapper

    return decorator
