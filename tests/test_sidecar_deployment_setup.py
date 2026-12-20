"""Deployment docs and bootstrap-script contracts (gh #18).

Run from the repo root (stdlib + pytest only):

    uv run --with pytest pytest tests/test_sidecar_deployment_setup.py

The structural tests pin docs/deployment.md coverage (fail-fast override,
submodule setup, SQL copy, verification, troubleshooting) and the README
pointer. The behavioral tests run tools/sidecar_deployment_setup.sh against
a tmp_path sandbox: a git-inited fake deployment plus a local file:// clone
of this repository as the submodule source — no network. Modern git refuses
file:// transport for submodule clones by default, so the tests enable
protocol.file only for the sandbox subprocess environment (never global git
config). test_fail_fast_override_stops_on_first_failure needs Docker and
runs the documented override command against a disposable ClickHouse
container it starts and tears down itself.
"""

import os
import pathlib
import re
import shutil
import subprocess
import time
import uuid

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
DEPLOYMENT_DOC = REPO_ROOT / 'docs' / 'deployment.md'
README = REPO_ROOT / 'README.md'
SETUP_SCRIPT = REPO_ROOT / 'tools' / 'sidecar_deployment_setup.sh'

MANAGED_SCRIPTS = sorted(p.name for p in (REPO_ROOT / 'clickhouse-init').glob('0[2-7]-*.sql'))
assert MANAGED_SCRIPTS, 'clickhouse-init/ must contain the sidecar init scripts'

# Enables file:// submodule clones for the sandbox subprocesses only.
GIT_FILE_PROTOCOL_ENV = {
    'GIT_CONFIG_COUNT': '1',
    'GIT_CONFIG_KEY_0': 'protocol.file.allow',
    'GIT_CONFIG_VALUE_0': 'always',
}

DOCKER_IMAGE = 'clickhouse/clickhouse-server:26.8'


# --------------------------------------------------------------------------
# Structural doc assertions
# --------------------------------------------------------------------------


def test_deployment_docs_contain_fail_fast_override() -> None:
    doc = DEPLOYMENT_DOC.read_text(encoding='utf-8')
    assert 'docker-compose.override.yaml' in doc
    assert 'set -e' in doc
    assert '--queries-file "$$f" || exit 1' in doc
    assert '${CLICKHOUSE_PASSWORD}' in doc

    readme = README.read_text(encoding='utf-8')
    assert 'docs/deployment.md' in readme, 'README must link the deployment walkthrough'
    assert 'fail fast' in readme, 'README must warn about the non-fail-fast init loop'


def test_deployment_docs_cover_walkthrough() -> None:
    doc = DEPLOYMENT_DOC.read_text(encoding='utf-8')
    # Step 1: submodule setup + SQL file movement.
    assert 'sidecar_deployment_setup.sh' in doc
    assert 'git submodule' in doc
    assert 'clickhouse-init/0[2-7]-*.sql' in doc
    # Step 2: compose service wiring via the README anchor.
    assert '#configuration-and-docker-compose' in doc
    # Step 4: bring-up verification.
    assert 'system.tables' in doc
    assert 'system.view_refreshes' in doc
    # Updating the sidecars.
    assert 'git submodule update --remote' in doc
    assert 'git add sidecars' in doc
    assert 'REMOVE TTL' in doc
    # Troubleshooting: init failure and the partial-day remedy.
    assert '--queries-file' in doc
    assert 'ALTER TABLE default.url_cosharing_pairs DELETE WHERE date = yesterday()' in doc
    assert 'mutations_sync' in doc
    assert 'SYSTEM WAIT VIEW' in doc


def _override_yaml_block() -> str:
    doc = DEPLOYMENT_DOC.read_text(encoding='utf-8')
    blocks = re.findall(r'```yaml\n(.*?)```', doc, flags=re.DOTALL)
    for block in blocks:
        if 'clickhouse-init:' in block:
            assert '- |' in block, 'the override must define its command as a literal block scalar'
            return block
    raise AssertionError('docs/deployment.md must contain a yaml block defining the clickhouse-init override')


def _override_shell_command() -> str:
    """The documented init-loop shell, exactly as Compose would run it after
    interpolation (block-scalar dedent, then Compose's ``$$`` -> ``$``)."""
    lines = _override_yaml_block().splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == '- |')
    body = [line for line in lines[start + 1:] if line.strip()]
    indent = len(body[0]) - len(body[0].lstrip())
    script = '\n'.join(line[indent:] for line in body)
    script = script.replace('$$', '$')
    assert script.startswith('set -e'), 'the documented loop must enable shell error exit'
    assert '|| exit 1' in script, 'the documented loop must exit nonzero on the first failing script'
    return script


def test_documented_override_matches_engine_loop_with_fail_fast() -> None:
    script = _override_shell_command()
    assert 'for f in /docker-entrypoint-initdb.d/*.sql' in script
    assert 'clickhouse-client --host clickhouse' in script
    assert '--queries-file "$f"' in script


# --------------------------------------------------------------------------
# Sandbox helpers
# --------------------------------------------------------------------------


def _git(*args: str, cwd: pathlib.Path) -> str:
    result = subprocess.run(
        ['git', *args],
        cwd=cwd,
        env=os.environ | GIT_FILE_PROTOCOL_ENV,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def _make_deployment(tmp_path: pathlib.Path) -> pathlib.Path:
    dep = tmp_path / 'deployment'
    dep.mkdir()
    (dep / 'docker-compose.yaml').write_text(
        'services:\n'
        '  clickhouse:\n'
        f'    image: {DOCKER_IMAGE}\n',
        encoding='utf-8',
    )
    init_dir = dep / 'clickhouse-init'
    init_dir.mkdir()
    # Mirrors the engine's 01-init.sql.
    (init_dir / '01-init.sql').write_text(
        'CREATE TABLE IF NOT EXISTS default.osprey_execution_results (\n'
        '    __action_id Int64,\n'
        '    __timestamp DateTime64(3),\n'
        '    __error_count Nullable(Int32)\n'
        ') ENGINE = MergeTree()\n'
        'ORDER BY (__action_id, __timestamp);\n',
        encoding='utf-8',
    )
    _git('init', '-q', cwd=dep)
    _git('config', 'user.email', 'sandbox@example.com', cwd=dep)
    _git('config', 'user.name', 'Sandbox', cwd=dep)
    _git('add', '-A', cwd=dep)
    _git('commit', '-q', '-m', 'init deployment', cwd=dep)
    return dep


def _make_sandbox(tmp_path: pathlib.Path) -> tuple[pathlib.Path, str]:
    """A fake deployment plus a local file:// clone of this repo; returns
    (deployment path, submodule URL)."""
    src = tmp_path / 'sidecars-src'
    subprocess.run(
        ['git', 'clone', '--quiet', f'file://{REPO_ROOT}', str(src)],
        env=os.environ | GIT_FILE_PROTOCOL_ENV,
        capture_output=True,
        text=True,
        check=True,
    )
    _git('config', 'user.email', 'sandbox@example.com', cwd=src)
    _git('config', 'user.name', 'Sandbox', cwd=src)
    return _make_deployment(tmp_path), f'file://{src}'


def _run_setup(dep: pathlib.Path, url: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ['bash', str(SETUP_SCRIPT), str(dep), '--submodule-url', url],
        env=os.environ | GIT_FILE_PROTOCOL_ENV,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )


def _submodule_head(dep: pathlib.Path) -> str:
    return _git('rev-parse', 'HEAD', cwd=dep / 'sidecars').strip()


# --------------------------------------------------------------------------
# Behavioral setup-script tests
# --------------------------------------------------------------------------


def test_setup_script_sandbox_run(tmp_path: pathlib.Path) -> None:
    dep, url = _make_sandbox(tmp_path)
    result = _run_setup(dep, url)
    assert result.returncode == 0, result.stderr

    submodule = dep / 'sidecars'
    assert (submodule / 'clickhouse-init').is_dir(), 'submodule must be checked out'
    assert 'sidecars' in _git('submodule', 'status', cwd=dep), 'submodule must be registered'

    for name in MANAGED_SCRIPTS:
        copied = dep / 'clickhouse-init' / name
        assert copied.is_file(), f'{name} must be copied into the deployment'
        assert copied.read_bytes() == (submodule / 'clickhouse-init' / name).read_bytes()

    # The deployment's own engine script is never touched.
    assert (dep / 'clickhouse-init' / '01-init.sql').is_file()
    # Next steps are printed for the operator.
    assert 'Configuration and Docker Compose' in result.stdout
    assert 'docs/deployment.md' in result.stdout


def test_setup_script_is_idempotent(tmp_path: pathlib.Path) -> None:
    dep, url = _make_sandbox(tmp_path)
    assert _run_setup(dep, url).returncode == 0

    managed = {name: dep / 'clickhouse-init' / name for name in MANAGED_SCRIPTS}
    mtimes_before = {name: path.stat().st_mtime_ns for name, path in managed.items()}

    result = _run_setup(dep, url)
    assert result.returncode == 0, result.stderr
    for name, path in managed.items():
        assert path.stat().st_mtime_ns == mtimes_before[name], f'{name} must not be rewritten when identical'
        assert (dep / 'sidecars' / 'clickhouse-init' / name).read_bytes() == path.read_bytes()


def test_setup_script_flags_drift_and_restores_source(tmp_path: pathlib.Path) -> None:
    dep, url = _make_sandbox(tmp_path)
    assert _run_setup(dep, url).returncode == 0

    drifted = dep / 'clickhouse-init' / MANAGED_SCRIPTS[0]
    drifted.write_text(drifted.read_text(encoding='utf-8') + '\n-- local drift\n', encoding='utf-8')

    result = _run_setup(dep, url)
    assert result.returncode == 0, result.stderr
    assert 'differs' in result.stdout, 'a changed file must get a printed diff summary'
    assert 'source of truth' in result.stdout
    source = (dep / 'sidecars' / 'clickhouse-init' / MANAGED_SCRIPTS[0]).read_bytes()
    assert drifted.read_bytes() == source, 'the submodule is the source of truth; drift must be overwritten'

    # A destination script the submodule no longer ships must warn loudly.
    stale = dep / 'clickhouse-init' / '06-removed-upstream.sql'
    stale.write_text('-- obsolete\n', encoding='utf-8')
    result = _run_setup(dep, url)
    assert result.returncode == 0, result.stderr
    assert 'WARNING' in result.stderr
    assert '06-removed-upstream.sql' in result.stderr


def test_setup_preserves_selected_submodule_upgrade(tmp_path: pathlib.Path) -> None:
    """Case (a), the documented staged workflow: git submodule update --remote,
    stage the gitlink, commit, then re-run the setup script — the upgraded
    commit must stay checked out and the new SQL must be copied."""
    dep, url = _make_sandbox(tmp_path)
    src = pathlib.Path(url.removeprefix('file://'))
    assert _run_setup(dep, url).returncode == 0

    target = src / 'clickhouse-init' / '03-url-overdispersion.sql'
    target.write_text(target.read_text(encoding='utf-8') + '\n-- upgrade marker commit B\n', encoding='utf-8')
    _git('add', '-A', cwd=src)
    _git('commit', '-q', '-m', 'commit B', cwd=src)
    head_b = _git('rev-parse', 'HEAD', cwd=src).strip()

    _git('submodule', 'update', '--remote', 'sidecars', cwd=dep)
    _git('add', 'sidecars', cwd=dep)

    result = _run_setup(dep, url)
    assert result.returncode == 0, result.stderr
    assert _submodule_head(dep) == head_b, 'the staged upgrade must not be reset to the recorded gitlink'
    copied = (dep / 'clickhouse-init' / '03-url-overdispersion.sql').read_text(encoding='utf-8')
    assert 'upgrade marker commit B' in copied, 'the upgraded SQL must be copied'

    # Case (b): an unstaged upgrade — the operator checks out a newer commit
    # inside the submodule without staging the parent gitlink. An
    # implementation that unconditionally runs `git submodule update --init`
    # would reset the checkout to the recorded gitlink and fail this test.
    dep_b, url_b = _make_sandbox(tmp_path / 'case-b')
    src_b = pathlib.Path(url_b.removeprefix('file://'))
    assert _run_setup(dep_b, url_b).returncode == 0
    head_a = _submodule_head(dep_b)

    target_b = src_b / 'clickhouse-init' / '03-url-overdispersion.sql'
    target_b.write_text(target_b.read_text(encoding='utf-8') + '\n-- unstaged upgrade marker\n', encoding='utf-8')
    _git('add', '-A', cwd=src_b)
    _git('commit', '-q', '-m', 'commit B (unstaged case)', cwd=src_b)
    head_b_unstaged = _git('rev-parse', 'HEAD', cwd=src_b).strip()
    assert head_b_unstaged != head_a

    _git('fetch', 'origin', cwd=dep_b / 'sidecars')
    _git('checkout', '-q', head_b_unstaged, cwd=dep_b / 'sidecars')

    result = _run_setup(dep_b, url_b)
    assert result.returncode == 0, result.stderr
    assert _submodule_head(dep_b) == head_b_unstaged, 'the operator-set checkout must survive a setup re-run'
    copied_b = (dep_b / 'clickhouse-init' / '03-url-overdispersion.sql').read_text(encoding='utf-8')
    assert 'unstaged upgrade marker' in copied_b


# --------------------------------------------------------------------------
# Docker-gated failure-path test
# --------------------------------------------------------------------------


def test_fail_fast_override_stops_on_first_failure(tmp_path: pathlib.Path) -> None:
    if shutil.which('docker') is None:
        pytest.skip('docker is not available')
    override = _override_yaml_block()
    loop_script = _override_shell_command()

    tag = uuid.uuid4().hex[:8]
    project = tmp_path / 'compose-project'
    project.mkdir()
    scripts_dir = project / 'clickhouse-init'
    scripts_dir.mkdir()
    # Ordered scripts: pass -> fail -> sentinel. The failure must stop the
    # loop before the sentinel runs.
    (scripts_dir / '01-pass.sql').write_text(
        'CREATE TABLE IF NOT EXISTS default.it_ok_table (x UInt8) ENGINE = MergeTree() ORDER BY x;\n',
        encoding='utf-8',
    )
    (scripts_dir / '02-fail.sql').write_text(
        'ALTER TABLE default.it_missing_table ADD COLUMN ghost UInt8;\n',
        encoding='utf-8',
    )
    (scripts_dir / '03-sentinel.sql').write_text(
        'CREATE TABLE IF NOT EXISTS default.it_sentinel_table (x UInt8) ENGINE = MergeTree() ORDER BY x;\n',
        encoding='utf-8',
    )
    base = project / 'docker-compose.yaml'
    # Mirrors the engine's clickhouse-init service definition.
    base.write_text(
        'services:\n'
        '  clickhouse:\n'
        f'    image: {DOCKER_IMAGE}\n'
        '    environment:\n'
        '      CLICKHOUSE_PASSWORD: ${CLICKHOUSE_PASSWORD}\n'
        '  clickhouse-init:\n'
        f'    image: {DOCKER_IMAGE}\n'
        '    depends_on:\n'
        '      clickhouse:\n'
        '        condition: service_healthy\n'
        '    volumes:\n'
        '      - ./clickhouse-init:/docker-entrypoint-initdb.d:ro\n'
        '    entrypoint: ["/bin/sh", "-c"]\n'
        '    command:\n'
        '      - |\n'
        '        for f in /docker-entrypoint-initdb.d/*.sql; do\n'
        '          echo "Running $$f..."\n'
        '          clickhouse-client --host clickhouse --password ${CLICKHOUSE_PASSWORD} --queries-file "$$f"\n'
        '        done\n'
        '    restart: "no"\n',
        encoding='utf-8',
    )
    (project / 'docker-compose.override.yaml').write_text(override, encoding='utf-8')

    compose_env = os.environ | {'CLICKHOUSE_PASSWORD': ''}
    resolved = subprocess.run(
        ['docker', 'compose', '-f', str(base), '-f', str(project / 'docker-compose.override.yaml'), 'config'],
        cwd=project,
        env=compose_env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert resolved.returncode == 0, f'documented override is not valid Compose: {resolved.stderr}'

    network = f'sidecar-init-it-{tag}'
    server = f'sidecar-init-it-clickhouse-{tag}'
    runner = f'sidecar-init-it-runner-{tag}'
    # The deployment always runs with a real CLICKHOUSE_PASSWORD; the
    # image's empty-password degenerate case authenticates differently, so
    # the disposable server and the init loop share a real one here.
    password = f'it-{tag}'
    subprocess.run(['docker', 'network', 'create', network], check=True, capture_output=True, text=True, timeout=60)
    try:
        subprocess.run(
            [
                'docker', 'run', '-d', '--name', server,
                '--network', network, '--network-alias', 'clickhouse',
                '-e', f'CLICKHOUSE_PASSWORD={password}',
                DOCKER_IMAGE,
            ],
            check=True, capture_output=True, text=True, timeout=120,
        )

        def _server_ready() -> bool:
            probe = subprocess.run(
                ['docker', 'exec', server, 'clickhouse-client', '--password', password, '--query', 'SELECT 1'],
                capture_output=True, text=True, check=False, timeout=30,
            )
            return probe.returncode == 0

        for _ in range(60):
            if _server_ready():
                break
            time.sleep(2)
        else:
            raise AssertionError('disposable ClickHouse container never became ready')

        subprocess.run(
            [
                'docker', 'run', '-d', '--name', runner,
                '--network', network,
                '-v', f'{scripts_dir}:/docker-entrypoint-initdb.d:ro',
                '-e', f'CLICKHOUSE_PASSWORD={password}',
                '--entrypoint', '/bin/sh',
                DOCKER_IMAGE,
                '-c', loop_script,
            ],
            check=True, capture_output=True, text=True, timeout=120,
        )
        wait = subprocess.run(
            ['docker', 'wait', runner], capture_output=True, text=True, check=True, timeout=300
        )
        exit_code = int(wait.stdout.strip())

        assert exit_code != 0, 'the init loop must fail on the first broken script'
        (ok_table,) = subprocess.run(
            ['docker', 'exec', server, 'clickhouse-client', '--password', password, '--query', 'EXISTS TABLE default.it_ok_table'],
            capture_output=True, text=True, check=True, timeout=30,
        ).stdout.split()
        assert ok_table == '1', 'the script before the failure must have applied'
        (sentinel,) = subprocess.run(
            ['docker', 'exec', server, 'clickhouse-client', '--password', password, '--query', 'EXISTS TABLE default.it_sentinel_table'],
            capture_output=True, text=True, check=True, timeout=30,
        ).stdout.split()
        assert sentinel == '0', 'the sentinel script after the failure must not have executed'
    finally:
        subprocess.run(['docker', 'rm', '-f', runner, server], capture_output=True, text=True, timeout=120)
        subprocess.run(['docker', 'network', 'rm', network], capture_output=True, text=True, timeout=120)
