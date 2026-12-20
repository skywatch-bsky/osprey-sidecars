import importlib.util
import os
import sys
from pathlib import Path

import pytest

FT_GUARD_PATH = Path(__file__).resolve().parent.parent / 'tools' / 'ft_guard.py'


def load_ft_guard():
    spec = importlib.util.spec_from_file_location('ft_guard_under_test', FT_GUARD_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_with_probes(monkeypatch, py_gil_disabled, gil_enabled):
    module = load_ft_guard()
    monkeypatch.setattr(module.sysconfig, 'get_config_var', lambda name: py_gil_disabled)
    monkeypatch.setattr(sys, '_is_gil_enabled', lambda: gil_enabled)
    return module


@pytest.mark.parametrize('py_gil_disabled', [None, 0, '0'])
def test_configure_rejects_non_free_threaded_build(monkeypatch, py_gil_disabled):
    ft_guard = load_with_probes(monkeypatch, py_gil_disabled, gil_enabled=True)
    with pytest.raises(RuntimeError, match='not a free-threaded interpreter'):
        ft_guard.pytest_configure(config=None)


def test_configure_accepts_free_threaded_build(monkeypatch):
    ft_guard = load_with_probes(monkeypatch, py_gil_disabled=1, gil_enabled=False)
    ft_guard.pytest_configure(config=None)


def test_sessionfinish_fails_run_when_gil_reenabled(monkeypatch):
    ft_guard = load_with_probes(monkeypatch, py_gil_disabled=1, gil_enabled=True)
    exits = []
    monkeypatch.setattr(ft_guard.pytest, 'exit', lambda reason, returncode=None: exits.append((reason, returncode)))

    ft_guard.pytest_sessionfinish(session=None, exitstatus=0)

    assert len(exits) == 1
    reason, returncode = exits[0]
    assert 'GIL was re-enabled' in reason
    assert returncode not in (None, 0), 'the finish gate must produce a non-zero exit code'


def test_sessionfinish_passes_when_gil_still_off(monkeypatch):
    ft_guard = load_with_probes(monkeypatch, py_gil_disabled=1, gil_enabled=False)
    exits = []
    monkeypatch.setattr(ft_guard.pytest, 'exit', lambda reason, returncode=None: exits.append((reason, returncode)))

    ft_guard.pytest_sessionfinish(session=None, exitstatus=0)

    assert exits == []


def test_plugin_never_sets_python_gil(monkeypatch):
    monkeypatch.delenv('PYTHON_GIL', raising=False)
    ft_guard = load_with_probes(monkeypatch, py_gil_disabled=1, gil_enabled=False)
    ft_guard.pytest_configure(config=None)
    ft_guard.pytest_sessionfinish(session=None, exitstatus=0)
    assert 'PYTHON_GIL' not in os.environ
