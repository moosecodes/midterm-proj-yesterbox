"""Step 12A offline regression checks. No Gmail/OpenAI or Docker daemon needed."""
import os
import stat
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_docker_uses_narrow_copy_and_secret_exclusions():
    dockerfile = (ROOT / 'deploy' / 'Dockerfile').read_text()
    ignore = (ROOT / '.dockerignore').read_text()
    assert 'COPY . .' not in dockerfile
    assert 'COPY api/ ./api/' in dockerfile
    assert 'COPY *.py ./' in dockerfile
    for excluded in ('**', '**/.env', '**/.env.*', '**/token*.json', '**/*.sqlite3', '**/.yesterbox_cache/**', '**/.git/**'):
        assert excluded in ignore
    assert 'COPY frontend/' not in dockerfile


def test_worker_error_log_redacts_exception(caplog, monkeypatch, tmp_path):
    from api.jobs import create_job
    from api.worker import run_once
    monkeypatch.setenv('YESTERBOX_JOBS_DB', str(tmp_path / 'jobs.sqlite3'))
    create_job()
    with caplog.at_level('ERROR'):
        run_once(lambda: (_ for _ in ()).throw(ValueError('PRIVATE_EXAMPLE_EMAIL_CONTENT')))
    assert 'PRIVATE_EXAMPLE_EMAIL_CONTENT' not in caplog.text
    assert 'code=assessment_failed' in caplog.text


def test_jobs_database_is_private_and_not_symlink(monkeypatch, tmp_path):
    from api.jobs import create_job
    db = tmp_path / 'jobs.sqlite3'
    monkeypatch.setenv('YESTERBOX_JOBS_DB', str(db))
    create_job()
    if os.name == 'posix':
        assert stat.S_IMODE(db.stat().st_mode) == 0o600
        os.chmod(db, 0o644)
        create_job()
        assert stat.S_IMODE(db.stat().st_mode) == 0o600
    alias = tmp_path / 'link.sqlite3'
    alias.symlink_to(db)
    monkeypatch.setenv('YESTERBOX_JOBS_DB', str(alias))
    with pytest.raises(RuntimeError, match='symlink'):
        create_job()


def test_cache_version_changed_after_prompt_revision():
    import ast
    source = (ROOT / 'assessment_cache.py').read_text()
    tree = ast.parse(source)
    version = next(node.value.value for node in tree.body if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == 'CACHE_VERSION' for target in node.targets))
    assert version == 'unified-assessment-prompt-2026-11-12-v3'
    # Run only the pure key function to avoid external Gmail/OpenAI imports.
    key_fn = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'assessment_cache_key')
    import hashlib, json
    from datetime import datetime
    ns = {'CACHE_VERSION': version, 'hashlib': hashlib, 'json':json, 'datetime':datetime, 'LOCAL_TZ':None}
    exec(compile(ast.Module(body=[key_fn],type_ignores=[]), '<cache-key>', 'exec'), ns)
    example = {'sender':'a', 'subject':'test', 'body':'hi'}
    key = ns['assessment_cache_key']
    assert key('a', example, 'owner', 'gpt-4o-mini', day='2026-11-03') != key(
        'a', example, 'owner', 'gpt-4o-mini', day='2026-11-03',
        version='unified-assessment-prompt-2026-10-29-v1')


def test_review_queue_has_stale_response_guards():
    frontend = (ROOT / "frontend/src/ReviewQueue.tsx").read_text()
    safety = (ROOT / "frontend/src/draftSafety.ts").read_text()

    # ReviewQueue must validate asynchronous preview context.
    assert "draftSafetyRef.current.isCurrentPreview(messageId, requestId)" in frontend
    assert "draftSafetyRef.current.acceptsPreview(messageId, requestId, draft.message_id)" in frontend

    # Safety module must reject responses for another email.
    assert "selected === messageId" in safety
    assert "previewRevision === revision" in safety
    assert "responseMessageId === messageId" in safety
