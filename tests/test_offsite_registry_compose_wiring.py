"""Non-secret deployment contract for the independent deletion registry."""
from pathlib import Path


def _sections():
    text = (Path(__file__).resolve().parents[1] / 'deploy' /
            'compose.production.yaml').read_text()
    api = text.split('\n  api:\n', 1)[1].split('\n  worker:\n', 1)[0]
    worker = text.split('\n  worker:\n', 1)[1].split('\nnetworks:\n', 1)[0]
    return api, worker


def test_api_has_private_registry_bind_and_separate_env_file():
    api, worker = _sections()
    assert '${YESTERBOX_OFFSITE_DELETION_ENV_FILE:?' in api
    assert '${YESTERBOX_DELETION_REGISTRY_HOST_DIR:?' in api
    assert 'target: /app/.deletion-registry' in api
    assert 'create_host_path: false' in api
    assert 'yesterbox-data:/app/.yesterbox_cache' in api
    assert 'YESTERBOX_OFFSITE_DELETION_ENV_FILE' not in worker
    assert 'YESTERBOX_DELETION_REGISTRY_HOST_DIR' not in worker
    assert '/app/.deletion-registry' not in worker


def test_api_secret_credentials_are_not_shared_through_common_environment():
    api, worker = _sections()
    # The worker reuses &common-env via YAML alias; only API env_file may
    # contain AWS keys, bucket settings or the independent-registry path.
    assert 'AWS_ACCESS_KEY_ID:' not in api
    assert 'AWS_SECRET_ACCESS_KEY:' not in api
    assert 'YESTERBOX_OFFSITE_DELETION_BUCKET:' not in api
    assert 'YESTERBOX_DELETION_REGISTRY_DB:' not in api
    assert 'environment: *common-env' in worker
    assert 'env_file: ../.env.production.local' in worker


def test_runbook_keeps_deletion_disabled_and_registry_outside_backup_bucket():
    docs = (Path(__file__).resolve().parents[1] / 'docs' /
            'offsite-deletion-registry.md').read_text()
    assert 'YESTERBOX_ENABLE_ACCOUNT_DELETION=0' in docs
    assert '/opt/yesterbox/protected/deletion-registry' in docs
    assert '/opt/yesterbox/secrets/deletion-registry.env' in docs
    assert 'config --quiet' in docs
