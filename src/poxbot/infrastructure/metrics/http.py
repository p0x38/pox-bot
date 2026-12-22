from __future__ import annotations

from time import perf_counter
from types import SimpleNamespace
from typing import Any

import aiohttp
from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.trace import Span, Status, StatusCode

from ...shared.utils.metrics import Metrics


def _finish_span(
    context: SimpleNamespace,
    *,
    status_code: int | None = None,
    exception: BaseException | None = None,
) -> None:
    span: Span | None = getattr(context, 'otel_span', None)
    token = getattr(context, 'otel_context_token', None)

    if span is None:
        return

    try:
        if status_code is not None:
            span.set_attribute('http.response.status_code', status_code)

            if status_code >= 400:
                span.set_status(
                    Status(StatusCode.ERROR, f'HTTP {status_code}'),
                )

        if exception is not None:
            span.record_exception(exception)
            span.set_status(
                Status(StatusCode.ERROR, type(exception).__name__),
            )
    finally:
        span.end()

        if token is not None:
            otel_context.detach(token)


def create_http_trace_config(
    metrics: Metrics,
    *,
    client: str,
) -> aiohttp.TraceConfig:
    active_requests = 0
    tracer = metrics.tracer

    def request_labels(method: str, url: Any) -> dict[str, str]:
        return {
            'client': client,
            'method': method,
            'host': url.host or 'unknown',
        }

    def update_active_requests(value: int) -> None:
        metrics.set_gauge(
            name='poxbot_http_requests_in_progress',
            description='Number of active outbound HTTP requests.',
            value=value,
            labels={'client': client},
        )

    async def on_request_start(  # ruff: ignore[unused-async]
        session: aiohttp.ClientSession,
        context: SimpleNamespace,
        params: Any,
    ) -> None:
        nonlocal active_requests

        context.started_at = perf_counter()

        url = params.url
        attributes: dict[str, Any] = {
            'poxbot.http.client': client,
            'http.request.method': params.method,
            'server.address': url.host or 'unknown',
            'url.scheme': url.scheme,
        }

        if url.port is not None:
            attributes['server.port'] = url.port

        span = tracer.start_span(
            'http.client.request',
            kind=trace.SpanKind.CLIENT,
            attributes=attributes,
        )

        context.otel_span = span
        context.otel_context_token = otel_context.attach(
            trace.set_span_in_context(span),
        )

        active_requests += 1
        update_active_requests(active_requests)

        metrics.increment_counter(
            name='poxbot_http_requests_total',
            description='Total number of outbound HTTP requests.',
            labels=request_labels(params.method, url),
        )

    async def on_request_end(  # ruff: ignore[unused-async]
        session: aiohttp.ClientSession,
        context: SimpleNamespace,
        params: Any,
    ) -> None:
        nonlocal active_requests

        active_requests = max(0, active_requests - 1)
        update_active_requests(active_requests)

        labels = request_labels(params.method, params.url)
        status_code = params.response.status

        try:
            metrics.record_histogram(
                name='poxbot_http_request_duration_seconds',
                description='Time until an HTTP response is received.',
                value=perf_counter() - context.started_at,
                labels={
                    **labels,
                    'status_code': str(status_code),
                },
                unit='s',
            )

            if status_code >= 400:
                metrics.increment_counter(
                    name='poxbot_http_request_errors_total',
                    description='Number of HTTP requests returning error status codes.',
                    labels={
                        **labels,
                        'error_type': f'http_{status_code}',
                    },
                )
        finally:
            _finish_span(context, status_code=status_code)

    async def on_request_exception(  # ruff: ignore[unused-async]
        session: aiohttp.ClientSession,
        context: SimpleNamespace,
        params: Any,
    ) -> None:
        nonlocal active_requests

        active_requests = max(0, active_requests - 1)
        update_active_requests(active_requests)

        labels = request_labels(params.method, params.url)

        try:
            metrics.record_histogram(
                name='poxbot_http_request_duration_seconds',
                description='Time until an HTTP request fails.',
                value=perf_counter() - context.started_at,
                labels={
                    **labels,
                    'status_code': 'exception',
                },
                unit='s',
            )

            metrics.increment_counter(
                name='poxbot_http_request_errors_total',
                description='Number of failed HTTP requests.',
                labels={
                    **labels,
                    'error_type': type(params.exception).__name__,
                },
            )
        finally:
            _finish_span(
                context,
                exception=params.exception,
            )

    async def on_request_redirect(  # ruff: ignore[unused-async]
        session: aiohttp.ClientSession,
        context: SimpleNamespace,
        params: Any,
    ) -> None:
        span = getattr(context, 'otel_span', None)

        if span is not None:
            span.add_event(
                'http.request.redirect',
                {
                    'http.response.status_code': params.response.status,
                },
            )

    trace_config = aiohttp.TraceConfig()

    trace_config.on_request_start.append(on_request_start)
    trace_config.on_request_end.append(on_request_end)
    trace_config.on_request_exception.append(on_request_exception)
    trace_config.on_request_redirect.append(on_request_redirect)

    return trace_config
