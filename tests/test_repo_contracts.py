"""Repo-level contract tests for the Python 3.14 / uv / ruff / ty toolchain migration.

Run from the repo root (no root pyproject needed):

    uv run --with pytest pytest tests/test_repo_contracts.py

Standard library plus pytest only. These checks turn the migration's
inspection-style criteria into regression-sensitive tests; free-threaded
verdicts are imported from tests/ft_results.json (written by the Phase 7
harness, never asserted here).
"""

import ast
import datetime
import json
import pathlib
import subprocess
import tomllib

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

SIDECARS = [
    'account_entropy',
    'signup_anomaly',
    'url_overdispersion',
    'quote_overdispersion',
    'url_cosharing',
    'quote_cosharing',
    'exact_dup_classifier',
]

# Reviewed exceptions to the no-`__future__`-annotations policy (repo-root
# relative paths). Expected empty; add an entry only for a file demonstrably
# unable to drop the import (see the migration plan, Phase 2.4).
FUTURE_ANNOTATIONS_ALLOWLIST: set[str] = set()

FORBIDDEN_CLICKHOUSE_NAMES = {
    'pytz',
    'AsyncClient',
    'get_async_client',
    'executor_threads',
    'utc_tz_aware',
    'apply_server_timezone',
}


def _load_pyproject(sidecar: str) -> dict:
    path = REPO_ROOT / sidecar / 'pyproject.toml'
    return tomllib.loads(path.read_text(encoding='utf-8'))


def _python_sources() -> list[pathlib.Path]:
    files: list[pathlib.Path] = []
    for sidecar in SIDECARS:
        files.extend(sorted((REPO_ROOT / sidecar / 'src').rglob('*.py')))
        files.extend(sorted((REPO_ROOT / sidecar / 'tests').rglob('*.py')))
    return files


def test_all_pyprojects_use_uv_build_and_py314() -> None:
    for sidecar in SIDECARS:
        data = _load_pyproject(sidecar)
        build_system = data['build-system']
        assert build_system['build-backend'] == 'uv_build', sidecar
        assert any(str(req).startswith('uv_build') for req in build_system['requires']), sidecar
        assert data['project']['requires-python'] == '>=3.14', sidecar
        version_file = REPO_ROOT / sidecar / '.python-version'
        assert '3.14' in version_file.read_text(encoding='utf-8'), sidecar


def test_ruff_and_ty_config_canonical() -> None:
    for sidecar in SIDECARS:
        data = _load_pyproject(sidecar)
        ruff = data['tool']['ruff']
        assert ruff['target-version'] == 'py314', sidecar
        assert ruff['line-length'] == 120, sidecar
        lint = ruff['lint']
        assert set(lint['select']) == {'E', 'F', 'I', 'B', 'UP', 'SIM'}, sidecar
        assert set(lint['ignore']) == {'E501'}, sidecar
        assert 'dataclasses.field' in lint['flake8-bugbear']['extend-immutable-calls'], sidecar
        assert data['tool']['ty']['src']['include'] == ['src', 'tests'], sidecar
        dev_names = {str(dep).split('>=')[0] for dep in data['dependency-groups']['dev']}
        assert {'pytest', 'pytest-mock', 'ruff', 'ty'} <= dev_names, sidecar


def test_clickhouse_constraint_no_removed_api_usage() -> None:
    for sidecar in SIDECARS:
        deps = [str(dep) for dep in _load_pyproject(sidecar)['project']['dependencies']]
        assert any(dep.startswith('clickhouse-connect[tzdata]>=1.0,<2') for dep in deps), sidecar

    for py_file in _python_sources():
        rel = str(py_file.relative_to(REPO_ROOT))
        tree = ast.parse(py_file.read_text(encoding='utf-8'))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split('.')[0] not in FORBIDDEN_CLICKHOUSE_NAMES, rel
            elif isinstance(node, ast.ImportFrom):
                assert (node.module or '').split('.')[0] not in FORBIDDEN_CLICKHOUSE_NAMES, rel
            elif isinstance(node, ast.keyword):
                assert node.arg not in FORBIDDEN_CLICKHOUSE_NAMES, rel
            elif isinstance(node, (ast.Name, ast.Attribute)):
                ident = node.id if isinstance(node, ast.Name) else node.attr
                assert ident not in FORBIDDEN_CLICKHOUSE_NAMES, rel


def test_locks_present_and_committed() -> None:
    for sidecar in SIDECARS:
        lock = REPO_ROOT / sidecar / 'uv.lock'
        assert lock.is_file(), sidecar
        rel = str(lock.relative_to(REPO_ROOT))
        tracked = subprocess.run(
            ['git', 'ls-files', '--error-unmatch', rel],
            capture_output=True,
            text=True,
            cwd=REPO_ROOT,
            check=False,
        )
        assert tracked.returncode == 0, f'{rel} is not tracked in git'

    gitignore = (REPO_ROOT / '.gitignore').read_text(encoding='utf-8')
    for line in gitignore.splitlines():
        assert line.strip() != 'uv.lock', '.gitignore still lists uv.lock'


def test_locks_pin_uniform_clickhouse_connect_with_tzdata() -> None:
    versions: dict[str, str] = {}
    for sidecar in SIDECARS:
        data = tomllib.loads((REPO_ROOT / sidecar / 'uv.lock').read_text(encoding='utf-8'))
        driver = [pkg for pkg in data.get('package', []) if pkg.get('name') == 'clickhouse-connect']
        assert len(driver) == 1, sidecar
        versions[sidecar] = driver[0]['version']

        project_name = sidecar.replace('_', '-')
        project = [pkg for pkg in data['package'] if pkg.get('name') == project_name]
        assert len(project) == 1, sidecar
        deps = project[0].get('dependencies', [])
        assert any(
            dep.get('name') == 'clickhouse-connect' and 'tzdata' in (dep.get('extra') or dep.get('extras') or [])
            for dep in deps
        ), f'{sidecar}: tzdata extra is not activated on clickhouse-connect in the lock'

    assert len(set(versions.values())) == 1, f'sidecars lock different driver versions: {versions}'
    assert next(iter(versions.values())).split('.')[0] == '1', versions


def test_no_future_annotations_or_deprecated_typing_imports() -> None:
    for py_file in _python_sources():
        rel = str(py_file.relative_to(REPO_ROOT))
        if rel in FUTURE_ANNOTATIONS_ALLOWLIST:
            continue
        tree = ast.parse(py_file.read_text(encoding='utf-8'))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == '__future__':
                names = {alias.name for alias in node.names}
                assert not names & {'annotations'}, rel
            if isinstance(node, ast.ImportFrom) and node.module == 'typing':
                names = {alias.name for alias in node.names}
                assert not names & {'Sequence', 'Iterator'}, rel


def test_docs_document_runtime_and_tooling() -> None:
    readme = (REPO_ROOT / 'README.md').read_text(encoding='utf-8')
    assert 'Python 3.14' in readme
    assert 'PEP 703' in readme
    assert 'BLOCKED-RUNTIME' in readme
    assert 'BLOCKED-DEPENDENCY' in readme
    assert 'not adopted' in readme  # clickhouse-connect 1.x async client decision

    existing = [s for s in SIDECARS if s != 'exact_dup_classifier']
    for sidecar in existing:
        agents_md = (REPO_ROOT / sidecar / 'AGENTS.md').read_text(encoding='utf-8')
        verification_date = agents_md.split('Last verified: ', maxsplit=1)[1].splitlines()[0]
        parsed_date = datetime.date.fromisoformat(verification_date)
        assert parsed_date.isoformat() == verification_date, sidecar
        assert parsed_date >= datetime.date(2026, 11, 28), sidecar
        assert 'ty check' in agents_md, sidecar
    assert (REPO_ROOT / 'exact_dup_classifier' / 'AGENTS.md').is_file()


def test_dockerfile_contract() -> None:
    for sidecar in SIDECARS:
        lines = [
            line
            for line in (REPO_ROOT / sidecar / 'Dockerfile').read_text(encoding='utf-8').splitlines()
            if line.strip() and not line.lstrip().startswith('#')
        ]
        dockerfile = '\n'.join(lines)
        markers = [
            'FROM python:3.14-slim',
            'COPY --from=ghcr.io/astral-sh/uv',
            'COPY pyproject.toml uv.lock /app/',
            f'mkdir -p /app/src/{sidecar}',
            f'touch /app/src/{sidecar}/__init__.py',
            'uv sync --locked --no-dev',
            'COPY src/ /app/src/',
            f'CMD [".venv/bin/python", "-m", "{sidecar}.main"]',
        ]
        for marker in markers:
            assert marker in dockerfile, f'{sidecar}: missing {marker!r}'
        positions = [dockerfile.index(marker) for marker in markers]
        assert positions == sorted(positions), f'{sidecar}: essential Docker steps out of order'


def test_free_threading_results_match_readme() -> None:
    results = json.loads((REPO_ROOT / 'tests' / 'ft_results.json').read_text(encoding='utf-8'))
    assert set(results) == set(SIDECARS), 'ft_results.json must cover exactly the seven sidecars'

    readme_rows = []
    for line in (REPO_ROOT / 'README.md').read_text(encoding='utf-8').splitlines():
        if line.startswith('| `'):
            cells = [cell.strip() for cell in line.strip('|').split('|')]
            readme_rows.append(cells)

    for sidecar, entry in results.items():
        classification = entry['classification']
        assert classification in {'VERIFIED', 'BLOCKED-DEPENDENCY', 'BLOCKED-RUNTIME', 'UNVERIFIED'}, sidecar
        assert entry['checked_on'], sidecar
        matching_rows = [row for row in readme_rows if f'`{sidecar}`' in row[0]]
        assert matching_rows, f'{sidecar} missing from the README PEP 703 table'
        assert any(classification in row[1] for row in matching_rows), (
            f'{sidecar} README classification does not match ft_results.json ({classification})'
        )
        if classification != 'VERIFIED':
            assert entry['stage'] and entry['reason'], sidecar
