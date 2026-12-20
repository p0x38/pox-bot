from __future__ import annotations

from time import perf_counter
from types import SimpleNamespace
from typing import Any

import aiohttp

from ...shared.utils.metrics import Metrics


def create_http_trace_config(
    metrics: Metrics,
    *,
    client: str,
) -> aiohttp.TraceConfig:
    active_requests = 0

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

        active_requests += 1
        update_active_requests(active_requests)

        metrics.increment_counter(
            name='poxbot_http_requests_total',
            description='Total number of outbound HTTP requests.',
            labels=request_labels(params.method, params.url),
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

    async def on_request_exception(  # ruff: ignore[unused-async]
        session: aiohttp.ClientSession,
        context: SimpleNamespace,
        params: Any,
    ) -> None:
        nonlocal active_requests

        active_requests = max(0, active_requests - 1)
        update_active_requests(active_requests)

        labels = request_labels(params.method, params.url)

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

    trace_config = aiohttp.TraceConfig()

    trace_config.on_request_start.append(on_request_start)
    trace_config.on_request_end.append(on_request_end)
    trace_config.on_request_exception.append(on_request_exception)

    return trace_config
