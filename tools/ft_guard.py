"""pytest plugin enforcing a free-threaded (PEP 703) session for sidecar verification.

Loaded with `-p ft_guard` (repo root `tools/` on PYTHONPATH). At session start
the interpreter must report Py_GIL_DISABLED == 1; at session finish the GIL
must still be off. An imported C extension lacking free-threading support
silently re-enables the GIL at import time, so the finish check is what turns
that into a failed run and blocks a VERIFIED classification.

This plugin never sets PYTHON_GIL: forcing the GIL off would mask exactly the
unsupported-extension detection it exists to catch.
"""

import sys
import sysconfig

import pytest

_START_FAIL = (
    'ft_guard: not a free-threaded interpreter (Py_GIL_DISABLED != 1). '
    'Run pytest under `uv run --python 3.14t pytest -p ft_guard`.'
)
_FINISH_FAIL = (
    'ft_guard: the GIL was re-enabled during the session — an imported C '
    'extension lacks free-threading support, so this sidecar cannot be '
    'classified VERIFIED on the free-threaded build.'
)


def pytest_configure(config) -> None:
    if sysconfig.get_config_var('Py_GIL_DISABLED') != 1:
        raise RuntimeError(_START_FAIL)


def pytest_sessionfinish(session, exitstatus) -> None:
    if sys._is_gil_enabled():
        pytest.exit(_FINISH_FAIL, returncode=pytest.ExitCode.TESTS_FAILED)
