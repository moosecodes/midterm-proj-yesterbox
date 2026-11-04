"""Offline checks that prevent accidental weakening of CI's safety baseline."""
from pathlib import Path
import json

ROOT = Path(__file__).resolve().parents[1]


def test_ci_workflow_enforces_least_privilege_and_no_real_credentials():
    workflow = (ROOT / '.github/workflows/ci.yml').read_text()
    assert 'contents: read' in workflow
    assert 'OPENAI_API_KEY: sk-ci-placeholder-not-real' in workflow
    assert 'python -m pytest tests/ -q' in workflow
    assert 'YESTERBOX_MULTIUSER: "1"' in workflow
    assert 'test_security_integration_11c.py' in workflow
    assert 'npm ci' in workflow
    assert 'npm run build' in workflow
    assert 'npm test' in workflow
    assert 'docker compose up' not in workflow


def test_frontend_has_repeatable_test_command():
    package = json.loads((ROOT / 'frontend/package.json').read_text())
    command = package['scripts']['test']
    assert '--test' in command and 'tests/*.test.mjs' in command
    assert (ROOT / 'frontend/package-lock.json').exists()
