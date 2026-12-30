# pattern: Imperative Shell
"""OpenTelemetry setup and low-cardinality helpers for quote-overdispersion."""

import inspect
import logging
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from opentelemetry import metrics, trace
from opentelemetry.metrics import Counter, Histogram, Meter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricExporter, PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter
from opentelemetry.trace import Span, Tracer

from quote_overdispersion.config import TelemetryConfig

try:
    from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
    from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
except ImportError:  # pragma: no cover - dependency import guard
    OTLPMetricExporter = None  # type: ignore[assignment]
    OTLPSpanExporter = None  # type: ignore[assignment]

LOW_CARDINALITY_RUN_ATTRIBUTES = {
    'granularity',
    'rows_fetched',
    'rows_scored',
    'results_inserted',
    'anomaly_count',
    'had_rows',
}
LOW_CARDINALITY_METRIC_ATTRIBUTES = {'stage', 'granularity', 'had_rows', 'error.type'}
ALLOWED_STRING_ATTRIBUTE_VALUES = {
    'stage': {
        'run_cycle',
        'cycle',
        'fetch_aggregated_rows',
        'score_rows',
        'insert_results',
    },
    'granularity': {'daily', 'hourly'},
}
SHUTDOWN_TIMEOUT_MILLIS = 5_000
SHUTDOWN_JOIN_GRACE_SECONDS = 0.5
logger = logging.getLogger(__name__)
FORBIDDEN_ATTRIBUTE_KEYS = {
    'did',
    'user_id',
    'account',
    'url',
    'domain',
    'quoted_uri',
    'pds_host',
    'cluster_id',
    'rkey',
    'sample_urls',
    'sample_dids',
    'sample_rkeys',
    'shared_uris',
    'table',
    'query',
    'exception.message',
    'exception_message',
    'message',
}


@dataclass(frozen=True)
class TelemetryHandles:
    tracer: Tracer
    meter: Meter
    runs_total: Counter
    runs_failed_total: Counter
    run_duration_seconds: Histogram
    stage_duration_seconds: Histogram
    rows_fetched: Histogram
    rows_scored: Histogram
    results_inserted: Histogram
    anomaly_count: Histogram
    shutdown_callbacks: tuple[Any, ...] = ()

    def shutdown(self) -> None:
        for callback in self.shutdown_callbacks:
            _run_shutdown_callback(callback)


def _accepts_timeout_millis(callback: Any) -> bool:
    try:
        parameters = inspect.signature(callback).parameters
    except TypeError, ValueError:
        return False
    param = parameters.get('timeout_millis')
    if param is not None and param.kind in (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    ):
        return True
    return any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values())


def _run_shutdown_callback(callback: Any) -> None:
    errors: list[BaseException] = []
    pass_timeout = _accepts_timeout_millis(callback)

    def target() -> None:
        try:
            if pass_timeout:
                callback(timeout_millis=SHUTDOWN_TIMEOUT_MILLIS)
            else:
                callback()
        except Exception as exc:  # pragma: no cover - defensive shutdown guard
            errors.append(exc)

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(SHUTDOWN_TIMEOUT_MILLIS / 1_000 + SHUTDOWN_JOIN_GRACE_SECONDS)
    if thread.is_alive():
        logger.warning('telemetry shutdown callback timed out')
    for exc in errors:
        logger.warning('telemetry shutdown callback failed', extra={'error_type': type(exc).__name__})


def _resource(config: TelemetryConfig) -> Resource:
    return Resource.create(
        {
            'service.name': config.service_name,
            'service.version': config.service_version,
            'deployment.environment': config.environment,
        }
    )


def _make_instruments(tracer: Tracer, meter: Meter, shutdown_callbacks: tuple[Any, ...] = ()) -> TelemetryHandles:
    return TelemetryHandles(
        tracer=tracer,
        meter=meter,
        runs_total=meter.create_counter('quote_overdispersion.runs_total'),
        runs_failed_total=meter.create_counter('quote_overdispersion.runs_failed_total'),
        run_duration_seconds=meter.create_histogram('quote_overdispersion.run_duration_seconds'),
        stage_duration_seconds=meter.create_histogram('quote_overdispersion.stage_duration_seconds'),
        rows_fetched=meter.create_histogram('quote_overdispersion.rows_fetched'),
        rows_scored=meter.create_histogram('quote_overdispersion.rows_scored'),
        results_inserted=meter.create_histogram('quote_overdispersion.results_inserted'),
        anomaly_count=meter.create_histogram('quote_overdispersion.anomaly_count'),
        shutdown_callbacks=shutdown_callbacks,
    )


def noop_telemetry() -> TelemetryHandles:
    return _make_instruments(trace.get_tracer('quote_overdispersion'), metrics.get_meter('quote_overdispersion'))


def setup_telemetry(
    config: TelemetryConfig,
    *,
    span_exporter_factory: Callable[[], SpanExporter] | None = None,
    metric_exporter_factory: Callable[[], MetricExporter] | None = None,
) -> TelemetryHandles:
    if not config.enabled or (not config.traces_enabled and not config.metrics_enabled):
        return noop_telemetry()

    try:
        return _setup_telemetry(config, span_exporter_factory, metric_exporter_factory)
    except Exception as exc:  # pragma: no cover - defensive setup guard
        logger.warning('telemetry setup failed; falling back to no-op', extra={'error_type': type(exc).__name__})
        return noop_telemetry()


def _setup_telemetry(
    config: TelemetryConfig,
    span_exporter_factory: Callable[[], SpanExporter] | None = None,
    metric_exporter_factory: Callable[[], MetricExporter] | None = None,
) -> TelemetryHandles:
    resource = _resource(config)
    shutdown_callbacks: list[Any] = []

    if config.traces_enabled:
        if span_exporter_factory is not None:
            span_exporter = span_exporter_factory()
        else:
            if OTLPSpanExporter is None:
                raise RuntimeError('opentelemetry OTLP span exporter is unavailable')
            span_exporter = (
                OTLPSpanExporter(endpoint=config.otlp_endpoint) if config.otlp_endpoint else OTLPSpanExporter()
            )
        tracer_provider = TracerProvider(resource=resource)
        tracer_provider.add_span_processor(BatchSpanProcessor(span_exporter))
        trace.set_tracer_provider(tracer_provider)
        shutdown_callbacks.append(tracer_provider.shutdown)
        tracer = tracer_provider.get_tracer('quote_overdispersion')
    else:
        tracer = trace.get_tracer('quote_overdispersion')

    if config.metrics_enabled:
        if metric_exporter_factory is not None:
            metric_exporter = metric_exporter_factory()
        else:
            if OTLPMetricExporter is None:
                raise RuntimeError('opentelemetry OTLP metric exporter is unavailable')
            metric_exporter = (
                OTLPMetricExporter(endpoint=config.otlp_endpoint) if config.otlp_endpoint else OTLPMetricExporter()
            )
        metric_reader = PeriodicExportingMetricReader(metric_exporter)
        meter_provider = MeterProvider(resource=resource, metric_readers=[metric_reader])
        metrics.set_meter_provider(meter_provider)
        shutdown_callbacks.append(meter_provider.shutdown)
        meter = meter_provider.get_meter('quote_overdispersion')
    else:
        meter = metrics.get_meter('quote_overdispersion')

    return _make_instruments(tracer, meter, tuple(shutdown_callbacks))


def low_cardinality_attributes(attrs: dict[str, Any], *, include_run_date: bool = True) -> dict[str, Any]:
    allowed = set(LOW_CARDINALITY_METRIC_ATTRIBUTES) | set(LOW_CARDINALITY_RUN_ATTRIBUTES)
    if not include_run_date:
        allowed.discard('run_date')
    filtered: dict[str, Any] = {}
    for key, value in attrs.items():
        if key in FORBIDDEN_ATTRIBUTE_KEYS or key not in allowed or value is None:
            continue
        if isinstance(value, str):
            allowed_values = ALLOWED_STRING_ATTRIBUTE_VALUES.get(key)
            if allowed_values is not None and value not in allowed_values:
                continue
            filtered[key] = value
        elif isinstance(value, (bool, int, float)):
            filtered[key] = value
    return filtered


def set_run_attributes(span: Span, attrs: dict[str, Any]) -> None:
    for key, value in low_cardinality_attributes(attrs, include_run_date=True).items():
        span.set_attribute(key, value)


@contextmanager
def stage_span(handles: TelemetryHandles, name: str, **attrs: Any) -> Generator[Span]:
    start = time.monotonic()
    span_attrs = low_cardinality_attributes(attrs, include_run_date=True)
    metric_attrs = low_cardinality_attributes({'stage': name.rsplit('.', 1)[-1], **attrs}, include_run_date=False)
    with handles.tracer.start_as_current_span(
        name,
        attributes=span_attrs,
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            yield span
        except Exception as exc:
            span.set_attribute('error.type', type(exc).__name__)
            raise
        finally:
            handles.stage_duration_seconds.record(time.monotonic() - start, metric_attrs)


def record_run_metrics(
    handles: TelemetryHandles,
    duration_seconds: float,
    *,
    granularity: str,
    rows_fetched: int,
    rows_scored: int,
    results_inserted: int,
    anomaly_count: int,
    had_rows: bool,
) -> None:
    attrs = low_cardinality_attributes({'granularity': granularity, 'had_rows': had_rows}, include_run_date=False)
    handles.runs_total.add(1, attrs)
    handles.run_duration_seconds.record(duration_seconds, attrs)
    handles.rows_fetched.record(rows_fetched, attrs)
    handles.rows_scored.record(rows_scored, attrs)
    handles.results_inserted.record(results_inserted, attrs)
    handles.anomaly_count.record(anomaly_count, attrs)


def record_failure(handles: TelemetryHandles, stage: str, exc: BaseException) -> None:
    attrs = low_cardinality_attributes({'stage': stage, 'error.type': type(exc).__name__}, include_run_date=False)
    handles.runs_failed_total.add(1, attrs)
