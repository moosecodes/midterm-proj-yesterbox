"""Run deploy/install-edge-site.sh against a stand-in `sudo docker`.

Nothing touches a real edge: the stand-in records each Docker call, reports
which containers are "running", and can fail validate or reload on request.
"""
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'deploy' / 'install-edge-site.sh'
SITE = ROOT / 'deploy' / 'yesterbox.caddy'

pytestmark = pytest.mark.skipif(shutil.which('bash') is None, reason='bash required')

SUDO = r'''#!/usr/bin/env bash
# Called as: sudo docker ps --quiet --filter name=^/NAME$ --filter status=running
#        or: sudo docker exec NAME caddy validate|reload --config FILE
shift 1
echo "docker $*" >> "$STUB_LOG"
case "$1" in
  ps)
    name="${4#name=^/}"; name="${name%\$}"
    [[ " ${STUB_RUNNING:-} " == *" $name "* ]] && echo "id-$name"
    ;;
  exec)
    [[ "$4" == validate && -n "${STUB_VALIDATE_FAILS:-}" ]] && { echo "invalid" >&2; exit 1; }
    [[ "$4" == reload && -n "${STUB_RELOAD_FAILS:-}" ]] && { echo "reload failed" >&2; exit 1; }
    ;;
esac
exit 0
'''


@pytest.fixture
def run(tmp_path):
    (tmp_path / 'deploy').mkdir()
    shutil.copy(SCRIPT, tmp_path / 'deploy' / 'install-edge-site.sh')
    shutil.copy(SITE, tmp_path / 'deploy' / 'yesterbox.caddy')
    bin_dir, edge, sites = tmp_path / 'bin', tmp_path / 'edge', tmp_path / 'sites'
    bin_dir.mkdir(); sites.mkdir()
    sudo = bin_dir / 'sudo'
    sudo.write_text(SUDO)
    sudo.chmod(sudo.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / 'calls.log'

    def _run(edge_exists=True, running='edge-caddy-1', **env):
        log.write_text('')
        if edge_exists:
            edge.mkdir(exist_ok=True)
        result = subprocess.run(
            ['bash', str(tmp_path / 'deploy' / 'install-edge-site.sh')],
            capture_output=True, text=True, timeout=30,
            env={**os.environ, 'PATH': f'{bin_dir}{os.pathsep}{os.environ["PATH"]}',
                 'STUB_LOG': str(log), 'STUB_RUNNING': running,
                 'YESTERBOX_EDGE_DIR': str(edge), 'YESTERBOX_SITES_DIR': str(sites), **env})
        return result, log.read_text().splitlines()

    _run.installed = sites / 'yesterbox.caddy'
    return _run


VALIDATE = 'docker exec edge-caddy-1 caddy validate --config /etc/caddy/Caddyfile'
RELOAD = 'docker exec edge-caddy-1 caddy reload --config /etc/caddy/Caddyfile'


def test_skips_until_the_droplet_edge_exists(run):
    result, calls = run(edge_exists=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'does not exist yet' in result.stdout
    assert calls == [] and not run.installed.exists()


def test_installs_validates_and_reloads(run):
    result, calls = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert run.installed.read_text() == SITE.read_text()
    assert calls.index(VALIDATE) < calls.index(RELOAD)
    assert 'reloaded edge-caddy-1' in result.stdout


def test_does_nothing_when_unchanged(run):
    run.installed.write_text(SITE.read_text())
    result, calls = run()
    assert result.returncode == 0 and 'up to date' in result.stdout
    assert calls == []


def test_container_name_is_configurable(run):
    result, calls = run(running='other-edge', YESTERBOX_EDGE_CONTAINER='other-edge')
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'docker exec other-edge caddy reload --config /etc/caddy/Caddyfile' in calls


def test_skips_when_the_edge_is_not_running(run):
    result, calls = run(running='')
    assert result.returncode == 0 and 'edge-caddy-1 is not running' in result.stdout
    assert not [call for call in calls if call.startswith('docker exec')]
    assert not run.installed.exists()


def test_skips_while_yesterbox_own_edge_runs(run):
    # Before cutover, or after a rollback: the old edge imports the same directory.
    result, calls = run(running='edge-caddy-1 deploy-edge-1')
    assert result.returncode == 0 and 'deploy-edge-1' in result.stdout
    assert not [call for call in calls if call.startswith('docker exec')]
    assert not run.installed.exists()


@pytest.mark.parametrize('failure', ['STUB_VALIDATE_FAILS', 'STUB_RELOAD_FAILS'])
def test_failure_restores_the_previous_file(run, failure):
    run.installed.write_text('previous {\n}\n')
    result, calls = run(**{failure: '1'})
    assert result.returncode == 1
    assert run.installed.read_text() == 'previous {\n}\n'
    assert 'Restored the previous' in result.stdout
    if failure == 'STUB_VALIDATE_FAILS':
        assert RELOAD not in calls


def test_failure_removes_a_file_that_was_not_there_before(run):
    result, _ = run(STUB_VALIDATE_FAILS='1')
    assert result.returncode == 1 and not run.installed.exists()
    assert 'Removed' in result.stdout
