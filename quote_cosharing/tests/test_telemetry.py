from quote_cosharing.config import TelemetryConfig
from quote_cosharing.telemetry import low_cardinality_attributes, record_failure, setup_telemetry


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
            'had_pairs': True,
            'did': 'SECRET-did',
            'shared_uris': 'SECRET-shared_uris',
            'cluster_id': 'SECRET-cluster_id',
            'exception.message': 'secret message',
            'query': 'select secret',
        }
    )
    assert attrs == {'had_pairs': True}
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
    attrs = low_cardinality_attributes({'stage': 'fetch_pairs', 'error.type': 'ValueError'})
    assert attrs == {'stage': 'fetch_pairs', 'error.type': 'ValueError'}

    filtered = low_cardinality_attributes({'stage': 'did:plc:secret'})
    assert filtered == {}


def test_setup_telemetry_enabled_falls_back_to_noop_on_setup_failure(monkeypatch) -> None:
    import quote_cosharing.telemetry as telemetry_module

    def fail_setup(_config):
        raise RuntimeError('private setup failure')

    monkeypatch.setattr(telemetry_module, '_setup_telemetry', fail_setup)
    handles = setup_telemetry(
        TelemetryConfig(
            enabled=True,
            service_name='quote-cosharing',
            service_version='0.1.0',
            environment='test',
            otlp_endpoint=None,
            traces_enabled=True,
            metrics_enabled=True,
        )
    )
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

    import quote_cosharing.telemetry as telemetry_module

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
