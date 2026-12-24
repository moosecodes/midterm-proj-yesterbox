"""Run the real production deploy script against stand-in git/docker/curl commands.

Nothing is deployed and no network is used: the stand-ins only record what the
script asked for and keep a tiny "is the worker running" state.
"""
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'deploy' / 'deploy-production.sh'

pytestmark = pytest.mark.skipif(shutil.which('bash') is None, reason='bash required')

GIT = r'''#!/usr/bin/env bash
case "$*" in
  "branch --show-current") echo "${STUB_BRANCH:-main}" ;;
  "status --porcelain") printf '%s' "${STUB_DIRTY:-}" ;;
  "rev-parse HEAD") echo abc1234 ;;
  "log -1 --oneline") echo "abc1234 release" ;;
  *) echo "git $*" >> "$STUB_LOG" ;;
esac
'''

SUDO = r'''#!/usr/bin/env bash
# Called as: sudo docker compose --env-file F -f C <command...>
#        or: sudo docker <ps|exec> ...  (from install-edge-site.sh)
if [[ "$2" != "compose" ]]; then
  shift 1
  echo "docker $*" >> "$STUB_LOG"
  [[ "$1" == ps && "$*" == *"name=^/deploy-edge-1\$"* && -n "${STUB_OLD_EDGE_RUNNING:-}" ]] && echo old-edge-id
  [[ "$1" == pull && -n "${STUB_PULL_FAILS:-}" && "$2" == *"/$STUB_PULL_FAILS:"* ]] && exit 1
  exit 0
fi
shift 6
echo "compose $*" >> "$STUB_LOG"
case "$*" in
  "ps --status running --services worker") [[ -f "$STUB_STATE/worker" ]] && echo worker ;;
  "ps --status running --services web") echo web ;;
  "stop --timeout 30 worker") rm -f "$STUB_STATE/worker" ;;
  "up -d --no-build --no-deps worker") [[ -z "${STUB_WORKER_FAILS:-}" ]] && touch "$STUB_STATE/worker" ;;
  "ps --format json api") echo "{\"Health\": \"${STUB_API_HEALTH:-healthy}\"}" ;;
  "config --format json") echo "{\"services\": {\"api\": {\"environment\": {\"YESTERBOX_FRONTEND_URL\": \"https://${STUB_DOMAIN:-app.example.org}/\"}}}}" ;;
esac
exit 0
'''


@pytest.fixture
def run(tmp_path):
    (tmp_path / 'deploy').mkdir()
    shutil.copy(SCRIPT, tmp_path / 'deploy' / 'deploy-production.sh')
    shutil.copy(SCRIPT.with_name('install-edge-site.sh'), tmp_path / 'deploy' / 'install-edge-site.sh')
    (tmp_path / 'deploy' / 'yesterbox.caddy').write_text(
        '# Site block\napp.example.org {\n    reverse_proxy 127.0.0.1:8080\n}\n')
    (tmp_path / '.env.production.local').write_text('')
    bin_dir, state = tmp_path / 'bin', tmp_path / 'state'
    bin_dir.mkdir(); state.mkdir()
    for name, body in (('git', GIT), ('sudo', SUDO),
                       ('id', '#!/usr/bin/env bash\necho "${STUB_UID:-1000}"\n'),
                       ('curl', '#!/usr/bin/env bash\necho "curl $*" >> "$STUB_LOG"\n'),
                       ('sleep', '#!/usr/bin/env bash\nexit 0\n')):
        path = bin_dir / name
        path.write_text(body)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / 'calls.log'

    def _run(*args, worker_running=True, **env):
        log.write_text('')
        (state / 'worker').unlink(missing_ok=True)
        if worker_running:
            (state / 'worker').touch()
        result = subprocess.run(
            ['bash', str(tmp_path / 'deploy' / 'deploy-production.sh'), *args],
            capture_output=True, text=True, timeout=60,
            env={**os.environ, 'PATH': f'{bin_dir}{os.pathsep}{os.environ["PATH"]}',
                 'STUB_LOG': str(log), 'STUB_STATE': str(state),
                 **env})
        calls = log.read_text().splitlines()
        return result, calls, (state / 'worker').exists()

    return _run


REPO = 'ghcr.io/moosecodes/midterm-proj-yesterbox'
CHANGES = ('git fetch', 'git merge', 'docker pull', 'docker tag', 'compose stop', 'compose up')


def test_dry_run_reports_worker_state_and_changes_nothing(run):
    result, calls, worker_running = run('--dry-run', worker_running=True)
    assert result.returncode == 0, result.stderr
    assert 'Worker is running' in result.stdout and 'No deployment performed' in result.stdout
    assert 'compose config --quiet' in calls
    assert not [call for call in calls if call.startswith(CHANGES)]
    assert worker_running is True
    result, calls, _ = run('--dry-run', worker_running=False)
    assert 'Worker is not running' in result.stdout


def test_deploy_stops_then_restarts_a_running_worker(run):
    result, calls, worker_running = run(worker_running=True)
    assert result.returncode == 0, result.stdout + result.stderr
    order = [calls.index(step) for step in (
        'git merge --ff-only origin/main',
        f'docker pull {REPO}/api:abc1234',
        f'docker pull {REPO}/web:abc1234',
        f'docker tag {REPO}/api:abc1234 yesterbox-api:production',
        f'docker tag {REPO}/web:abc1234 yesterbox-web:production',
        'compose stop --timeout 30 worker',
        'compose up -d --no-build --no-deps api web',
        'compose up -d --no-build --no-deps worker',
        'curl --fail --silent --show-error --retry 10 --retry-delay 2 --retry-all-errors http://127.0.0.1:8080/health',
        'curl --fail --silent --show-error --retry 5 --retry-delay 2 https://app.example.org/health',
    )]
    assert order == sorted(order)
    assert worker_running is True and 'Deployment successful' in result.stdout
    assert 'edge-caddy-1 is not running' in result.stdout
    assert not [call for call in calls if call.startswith('docker exec')]


@pytest.mark.parametrize('missing', ['api', 'web'])
def test_missing_image_stops_before_anything_is_replaced(run, missing):
    result, calls, worker_running = run(worker_running=True, STUB_PULL_FAILS=missing)
    assert result.returncode == 1
    assert f'Could not pull {REPO}/{missing}:abc1234' in result.stdout
    assert not [call for call in calls if call.startswith(('docker tag', 'compose stop', 'compose up'))]
    assert worker_running is True


def test_ci_publishes_the_images_the_script_pulls():
    workflow = (ROOT / '.github/workflows/ci.yml').read_text()
    assert f'IMAGE_REPO: {REPO}\n' in workflow and f'IMAGE_REPO="{REPO}"\n' in SCRIPT.read_text()
    assert "github.event_name == 'push' && github.ref == 'refs/heads/main'" in workflow
    assert 'needs: [python, frontend, api-image]' in workflow


def test_deploy_starts_a_worker_that_was_not_running(run):
    result, calls, worker_running = run(worker_running=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not [call for call in calls if call.startswith('compose stop')]
    assert 'compose up -d --no-build --no-deps worker' in calls and worker_running is True


def test_unhealthy_api_fails_and_says_the_worker_is_down(run):
    result, calls, worker_running = run(worker_running=True, STUB_API_HEALTH='starting')
    assert result.returncode == 1
    assert 'API did not become healthy' in result.stdout
    assert 'worker is NOT running' in result.stdout
    assert 'compose up -d --no-build --no-deps worker' not in calls and worker_running is False


def test_worker_that_does_not_stay_up_fails_the_deploy(run):
    result, _, worker_running = run(worker_running=True, STUB_WORKER_FAILS='1')
    assert result.returncode == 1
    assert 'Worker did not stay running' in result.stdout and worker_running is False


@pytest.mark.parametrize('env, message', [
    ({'STUB_BRANCH': 'feature'}, 'must run from main'),
    ({'STUB_DIRTY': ' M file'}, 'not clean'),
    ({'STUB_DOMAIN': 'other.example.org'}, "serves 'app.example.org', but YESTERBOX_DOMAIN is 'other.example.org'"),
    ({'STUB_OLD_EDGE_RUNNING': '1'}, 'Run the droplet-edge cutover first'),
])
def test_preconditions_block_before_any_change(run, env, message):
    result, calls, _ = run(**env)
    assert result.returncode == 1 and message in result.stdout
    assert not [call for call in calls if call.startswith(CHANGES)]


def test_missing_env_file_blocks_even_a_dry_run(run, tmp_path):
    (tmp_path / '.env.production.local').unlink()
    result, calls, _ = run('--dry-run')
    assert result.returncode == 1 and 'Missing production environment file' in result.stdout
    assert calls == []


def test_refuses_to_run_as_root(run):
    result, calls, _ = run(STUB_UID='0')
    assert result.returncode == 1
    assert 'deploy user' in result.stdout
    assert not calls
