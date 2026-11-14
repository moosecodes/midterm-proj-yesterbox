"""CI must test the dependency versions production installs, and both must be pinned."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PIN = re.compile(r'^([A-Za-z0-9_.-]+)==([^\s;]+)', re.MULTILINE)


def _pins(name):
    return dict(PIN.findall((ROOT / name).read_text()))


def test_ci_lock_contains_exactly_the_runtime_pins():
    runtime, ci = _pins('requirements.lock'), _pins('requirements-ci.lock')
    assert len(runtime) > 20
    assert {name: ci.get(name) for name in runtime} == runtime


def test_lockfiles_pin_every_line():
    for name in ('requirements.lock', 'requirements-ci.lock'):
        for line in (ROOT / name).read_text().splitlines():
            if line and not line.lstrip().startswith('#'):
                assert PIN.match(line), f'{name}: unpinned requirement {line!r}'


def test_image_and_ci_install_from_the_lockfiles():
    dockerfile = (ROOT / 'deploy' / 'Dockerfile').read_text()
    workflow = (ROOT / '.github' / 'workflows' / 'ci.yml').read_text()
    assert 'pip install --no-cache-dir -r requirements.lock' in dockerfile
    assert 'pip install -r requirements-ci.lock' in workflow
    assert 'ruff check .' in workflow


def test_lockfile_is_allowed_into_the_docker_build_context():
    # .dockerignore is an allowlist: a file missing from it cannot be COPYed.
    assert '!requirements.lock' in (ROOT / '.dockerignore').read_text().splitlines()
