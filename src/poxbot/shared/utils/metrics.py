from __future__ import annotations

from collections.abc import Generator
from contextlib import asynccontextmanager, contextmanager
from threading import RLock
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.exporter.prometheus import PrometheusMetricReader
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ParentBasedTraceIdRatio
from prometheus_client import start_http_server

if TYPE_CHECKING:
    from ...config.schema import TraceConfig


OTLP_EXPORT_TIMEOUT_SECONDS = 10.0
OTLP_EXPORT_TIMEOUT_MILLISECONDS = 10_000


def resolve_otlp_endpoint(
    explicit: str | None,
    fallback: str | None,
) -> str | None:
    endpoint = fallback if explicit is None else explicit

    if endpoint is None:
        return None

    endpoint = endpoint.strip()

    if not endpoint:
        return None

    if not endpoint.startswith(('http://', 'https://')):
        endpoint = f'http://{endpoint}'

    return endpoint


class OTelCounterProxy:
    def __init__(
        self,
        meter: metrics.Meter,
        name: str,
        description: str,
        label_cache: dict[frozenset[tuple[str, Any]], OTelCounterProxy] | None = None,
    ):
        self.meter = meter
        self.name = name
        self.description = description
        self.real_counter = self.meter.create_counter(name, description=description)
        self._current_attributes: dict[str, Any] | MappingProxyType[str, Any] = {}
        self._label_cache = label_cache if label_cache is not None else {}

    def labels(self, **kwargs: Any) -> OTelCounterProxy:
        key = frozenset(kwargs.items())
        if key in self._label_cache:
            return self._label_cache[key]

        proxy = OTelCounterProxy(
            self.meter,
            self.name,
            self.description,
            label_cache=self._label_cache,
        )
        proxy.real_counter = self.real_counter
        proxy._current_attributes = MappingProxyType(dict(kwargs))
        self._label_cache[key] = proxy
        return proxy

    def inc(self, amount: int | float = 1) -> None:
        self.real_counter.add(amount, dict(self._current_attributes))

    def add(
        self,
        amount: int | float,
        attributes: dict[str, Any] | None = None,
    ) -> None:
        self.real_counter.add(amount, dict(attributes or {}))


class OTelGaugeProxy:
    def __init__(self, manager: Metrics, name: str, description: str):
        self.manager = manager
        self.name = name
        self.description = description
        self._current_attributes: dict[str, Any] = {}

    def labels(self, **kwargs: Any) -> OTelGaugeProxy:
        proxy = OTelGaugeProxy(self.manager, self.name, self.description)
        proxy._current_attributes = kwargs
        return proxy

    def set(self, value: int | float) -> None:
        self.manager.set_gauge(
            self.name,
            self.description,
            value,
            self._current_attributes,
        )


class Metrics:
    def __init__(self, config: TraceConfig):
        from ...infrastructure.logger import get_logger  # ruff: ignore[import-outside-top-level]

        self.logger = get_logger(
            __name__,
            prefix='TelemetryManager',
            display_name='TelemetryManager',
        )
        self.config = config
        self.resource = Resource(
            attributes={
                'service.name': 'pox-discord-bot',
                'service.instance.id': 'p0x38-discord.py-bot-2026',
            },
        )

        sampler = ParentBasedTraceIdRatio(config.sampling_ratio)
        trace_provider = TracerProvider(resource=self.resource, sampler=sampler)

        trace_endpoint = resolve_otlp_endpoint(
            config.otlp_traces_endpoint,
            config.opentelemetry_endpoint,
        )

        if trace_endpoint:
            trace_provider.add_span_processor(
                BatchSpanProcessor(
                    OTLPSpanExporter(
                        endpoint=trace_endpoint,
                        insecure=config.insecure,
                        timeout=OTLP_EXPORT_TIMEOUT_SECONDS,
                    ),
                    max_queue_size=config.max_batch_size * 4,
                    max_export_batch_size=config.max_batch_size,
                    schedule_delay_millis=config.export_interval_ms,
                ),
            )

        trace.set_tracer_provider(trace_provider)
        self.tracer = trace.get_tracer('pox-discord-bot-tracer')

        metric_readers = []
        metrics_endpoint = resolve_otlp_endpoint(
            config.otlp_metrics_endpoint,
            config.opentelemetry_endpoint,
        )

        if metrics_endpoint:
            metric_exporter = OTLPMetricExporter(
                endpoint=metrics_endpoint,
                insecure=config.insecure,
                timeout=OTLP_EXPORT_TIMEOUT_SECONDS,
            )

            metric_readers.append(
                PeriodicExportingMetricReader(
                    metric_exporter,
                    export_interval_millis=config.export_interval_ms,
                    export_timeout_millis=OTLP_EXPORT_TIMEOUT_MILLISECONDS,
                ),
            )

        prometheus_reader = PrometheusMetricReader()
        metric_readers.append(prometheus_reader)

        provider = MeterProvider(resource=self.resource, metric_readers=metric_readers)
        metrics.set_meter_provider(provider)
        self.meter = metrics.get_meter('pox-discord-bot-metrics')

        self._dynamic_counters: dict[str, OTelCounterProxy] = {}
        self._dynamic_gauges: dict[str, Any] = {}
        self._gauge_lock = RLock()
        self._gauge_values: dict[
            str,
            dict[
                frozenset[tuple[str, str]],
                tuple[int | float, dict[str, str]],
            ],
        ] = {}
        self._dynamic_histograms: dict[str, Any] = {}
        self._prometheus_server_started = False

    @staticmethod
    def _apply_span_attributes(
        span: Any,
        attributes: dict[str, Any],
    ) -> None:
        from ...infrastructure.logger.context import (  # ruff: ignore[import-outside-top-level]
            get_extension,
            get_request_id,
        )

        request_id = get_request_id()
        extension = get_extension()

        if request_id is not None:
            span.set_attribute('poxbot.request.id', request_id)

        if extension is not None:
            span.set_attribute('poxbot.extension.name', extension)

        for key, value in attributes.items():
            if value is not None:
                span.set_attribute(key, value)

    def start_server(self):
        if self._prometheus_server_started:
            return

        metrics_endpoint = resolve_otlp_endpoint(
            self.config.otlp_metrics_endpoint,
            self.config.opentelemetry_endpoint,
        )

        if metrics_endpoint is not None:
            return

        start_http_server(
            addr=self.config.prometheus_host,
            port=self.config.prometheus_server_port,
        )

        self._prometheus_server_started = True

        self.logger.info(
            'Prometheus metrics endpoint listening on http://%s:%d',
            self.config.prometheus_host,
            self.config.prometheus_server_port,
        )

    def increment_counter(
        self,
        name: str,
        description: str,
        amount: int | float = 1,
        labels: dict[str, str] | None = None,
    ):
        if name not in self._dynamic_counters:
            self._dynamic_counters[name] = OTelCounterProxy(
                self.meter,
                name,
                description,
            )

        self._dynamic_counters[name].add(amount, attributes=labels)

    def set_gauge(
        self,
        name: str,
        description: str,
        value: int | float,
        labels: dict[str, str] | None = None,
    ):
        attributes = dict(labels or {})
        attributes_key = frozenset(attributes.items())

        with self._gauge_lock:
            series = self._gauge_values.setdefault(name, {})
            series[attributes_key] = (value, attributes)

            if name not in self._dynamic_gauges:

                def callback(options: Any) -> list[metrics.Observation]:
                    with self._gauge_lock:
                        snapshot = tuple(series.values())

                    return [metrics.Observation(val, attrs) for val, attrs in snapshot]

                self._dynamic_gauges[name] = self.meter.create_observable_gauge(
                    name,
                    description=description,
                    callbacks=[callback],
                )

    def gauge(self, name: str, description: str = '') -> OTelGaugeProxy:
        return OTelGaugeProxy(self, name, description)

    def record_histogram(
        self,
        name: str,
        description: str,
        value: float,
        labels: dict[str, str] | None = None,
        unit: str = 's',
    ):
        if name not in self._dynamic_histograms:
            self._dynamic_histograms[name] = self.meter.create_histogram(
                name,
                description=description,
                unit=unit,
            )
        self._dynamic_histograms[name].record(value, labels or {})

    @contextmanager
    def span(self, name: str, **attributes) -> Generator[Any, None, None]:
        with self.tracer.start_as_current_span(name) as span:
            self._apply_span_attributes(span, attributes)
            yield span

    @asynccontextmanager
    async def span_async(self, name: str, **attributes):
        with self.tracer.start_as_current_span(name) as span:
            self._apply_span_attributes(span, attributes)
            yield span


_process_metrics: Metrics | None = None


def get_or_create_metrics(config: TraceConfig) -> Metrics:
    global _process_metrics  # ruff: ignore[global-statement]

    if _process_metrics is None:
        _process_metrics = Metrics(config)

    return _process_metrics
