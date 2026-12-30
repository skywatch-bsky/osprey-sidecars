from url_overdispersion.config import TelemetryConfig
from url_overdispersion.telemetry import low_cardinality_attributes, record_failure, setup_telemetry


class RecordingCounter:
    def __init__(self) -> None:
        self.calls = []

    def add(self, value, attributes=None) -> None:
        self.calls.append((value, attributes or {}))


def test_setup_telemetry_disabled_returns_usable_handles(monkeypatch) -> None:
    monkeypatch.delenv('OTEL_EXPORTER_OTLP_ENDPOINT', raising=False)
    handles = setup_telemetry(TelemetryConfig.disabled())
    handles.runs_total.add(1, {})
    handles.run_duration_seconds.record(0.1, {})
    handles.shutdown()


def test_low_cardinality_attributes_filters_forbidden_keys() -> None:
    attrs = low_cardinality_attributes(
        {
            'granularity': 'daily',
            'domain': 'SECRET-domain',
            'sample_urls': 'SECRET-sample_urls',
            'sample_dids': 'SECRET-sample_dids',
            'exception.message': 'secret message',
            'query': 'select secret',
        }
    )
    assert attrs == {'granularity': 'daily'}
    rendered = repr(attrs)
    for secret in ['SECRET-', 'secret message', 'select secret']:
        assert secret not in rendered


def test_record_failure_uses_error_type_not_exception_message() -> None:
    handles = setup_telemetry(TelemetryConfig.disabled())
    counter = RecordingCounter()
    object.__setattr__(handles, 'runs_failed_total', counter)
    exc = RuntimeError('this exception message is private')
    record_failure(handles, 'run_cycle', exc)
    assert counter.calls == [(1, {'stage': 'run_cycle', 'error.type': 'RuntimeError'})]
    assert 'private' not in repr(counter.calls)


def test_low_cardinality_attributes_drops_unexpected_string_values() -> None:
    attrs = low_cardinality_attributes({'stage': 'fetch_aggregated_rows', 'error.type': 'ValueError'})
    assert attrs == {'stage': 'fetch_aggregated_rows', 'error.type': 'ValueError'}

    filtered = low_cardinality_attributes({'stage': 'did:plc:secret'})
    assert filtered == {}

    filtered_granularity = low_cardinality_attributes({'granularity': 'did:plc:secret'})
    assert filtered_granularity == {}


def test_setup_telemetry_enabled_falls_back_to_noop_on_setup_failure(monkeypatch) -> None:
    import url_overdispersion.telemetry as telemetry_module

    entered: list[object] = []

    def fail_setup(*args, **kwargs):
        entered.append(args)
        raise RuntimeError('private setup failure')

    monkeypatch.setattr(telemetry_module, '_setup_telemetry', fail_setup)
    handles = setup_telemetry(
        TelemetryConfig(
            enabled=True,
            service_name='url-overdispersion',
            service_version='0.1.0',
            environment='test',
            otlp_endpoint=None,
            traces_enabled=True,
            metrics_enabled=True,
        )
    )
    assert entered, 'fallback came from an unexpected failure, not the failure stub'
    handles.runs_total.add(1, {})
    handles.shutdown()


def test_shutdown_runs_remaining_callbacks_when_one_fails() -> None:
    handles = setup_telemetry(TelemetryConfig.disabled())
    calls: list[str] = []

    def fail_callback(**_kwargs) -> None:
        calls.append('fail')
        raise RuntimeError('private shutdown failure')

    def success_callback(**_kwargs) -> None:
        calls.append('success')

    object.__setattr__(handles, 'shutdown_callbacks', (fail_callback, success_callback))
    handles.shutdown()
    assert calls == ['fail', 'success']


def test_shutdown_does_not_double_invoke_callback_raising_type_error_in_body(caplog) -> None:
    import logging

    handles = setup_telemetry(TelemetryConfig.disabled())
    calls: list[int] = []

    def body_type_error(timeout_millis: int = 0) -> None:
        calls.append(timeout_millis)
        raise TypeError('internal type error')

    def zero_arg_callback() -> None:
        calls.append(-1)

    object.__setattr__(handles, 'shutdown_callbacks', (body_type_error, zero_arg_callback))
    with caplog.at_level(logging.WARNING):
        handles.shutdown()

    assert calls == [5_000, -1]
    failures = [r for r in caplog.records if r.getMessage() == 'telemetry shutdown callback failed']
    assert len(failures) == 1
    assert getattr(failures[0], 'error_type', None) == 'TypeError'


def test_shutdown_join_grace_avoids_spurious_timeout_and_bounds_hanging_callback(monkeypatch, caplog) -> None:
    import logging
    import threading
    import time

    import url_overdispersion.telemetry as telemetry_module

    monkeypatch.setattr(telemetry_module, 'SHUTDOWN_TIMEOUT_MILLIS', 50)
    monkeypatch.setattr(telemetry_module, 'SHUTDOWN_JOIN_GRACE_SECONDS', 0.2)
    handles = setup_telemetry(TelemetryConfig.disabled())

    def full_budget_callback(timeout_millis: int = 0) -> None:
        time.sleep(timeout_millis / 1_000)

    object.__setattr__(handles, 'shutdown_callbacks', (full_budget_callback,))
    with caplog.at_level(logging.WARNING):
        handles.shutdown()
    assert not [r for r in caplog.records if 'timed out' in r.getMessage()]

    release = threading.Event()

    def hanging_callback(timeout_millis: int = 0) -> None:
        release.wait(timeout=5.0)

    caplog.clear()
    object.__setattr__(handles, 'shutdown_callbacks', (hanging_callback,))
    start = time.monotonic()
    try:
        with caplog.at_level(logging.WARNING):
            handles.shutdown()
        elapsed = time.monotonic() - start
        assert elapsed < 1.5
        assert [r for r in caplog.records if r.getMessage() == 'telemetry shutdown callback timed out']
    finally:
        release.set()


def test_enabled_telemetry_records_and_exports(monkeypatch) -> None:
    """Drive the real enabled setup_telemetry path end to end.

    Both production worker threads (BatchSpanProcessor, PeriodicExportingMetricReader)
    are constructed and exercised; only the network exporters are swapped for
    in-memory test doubles. Uses bounded event waits, never sleeps.
    """
    import threading
    import time

    from opentelemetry import metrics, trace
    from opentelemetry.sdk.metrics.export import MetricExporter, MetricExportResult
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    import url_overdispersion.telemetry as telemetry_module

    # Keep global provider registration isolated per test run; the real SDK
    # providers, processors and reader are still constructed and shut down.
    monkeypatch.setattr(trace, 'set_tracer_provider', lambda _provider: None)
    monkeypatch.setattr(metrics, 'set_meter_provider', lambda _provider: None)

    class CollectingMetricExporter(MetricExporter):
        def __init__(self) -> None:
            super().__init__()
            self.batches: list[object] = []

        def export(self, metrics_data, timeout_millis: float = 10_000, **_kwargs):
            self.batches.append(metrics_data)
            return MetricExportResult.SUCCESS

        def shutdown(self, timeout_millis: float = 30_000, **_kwargs) -> None:
            return None

        def force_flush(self, timeout_millis: float = 30_000, **_kwargs) -> bool:
            return True

    span_exporter = InMemorySpanExporter()
    metric_exporter = CollectingMetricExporter()
    baseline = {thread.name for thread in threading.enumerate()}
    handles = telemetry_module.setup_telemetry(
        TelemetryConfig(
            enabled=True,
            service_name='url-overdispersion',
            service_version='0.1.0',
            environment='test',
            otlp_endpoint=None,
            traces_enabled=True,
            metrics_enabled=True,
        ),
        span_exporter_factory=lambda: span_exporter,
        metric_exporter_factory=lambda: metric_exporter,
    )

    assert handles.shutdown_callbacks, 'expected real providers, not no-op handles'

    baseline_names = set(baseline)
    shut_down = False
    try:
        with handles.tracer.start_as_current_span('enabled-telemetry-smoke'):
            pass
        handles.runs_total.add(1, {})
        worker_threads = [
            thread
            for thread in threading.enumerate()
            if thread.name not in baseline_names
            and ('BatchSpan' in thread.name or 'PeriodicExportingMetricReader' in thread.name)
        ]
        worker_names = [thread.name for thread in worker_threads]
        assert any('BatchSpan' in name for name in worker_names), worker_names
        assert any('PeriodicExportingMetricReader' in name for name in worker_names), worker_names

        handles.shutdown()  # flushes and joins both worker threads
        shut_down = True

        assert span_exporter.get_finished_spans(), 'no span reached the in-memory sink'
        assert metric_exporter.batches, 'no metric reached the collecting sink'

        deadline = time.monotonic() + 5.0
        stopped = threading.Event()
        while any(thread.is_alive() for thread in worker_threads) and time.monotonic() < deadline:
            stopped.wait(0.05)
        assert not any(thread.is_alive() for thread in worker_threads), 'worker threads outlived shutdown'
    finally:
        if not shut_down:
            handles.shutdown()  # failure-path cleanup: stop worker threads before surfacing the failure
