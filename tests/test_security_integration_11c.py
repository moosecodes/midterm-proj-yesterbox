"""Step 11C: offline security integration tests against real Yesterbox routes.

No Google API, Gmail, OpenAI, or production databases are accessed.
The synthetic login route exists ONLY on the isolated test application.
"""
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from api import session_store
from api.jobs import create_job
from api.tenant import install_tenant_api
from api.web_auth import install_web_auth
from api.metrics import install_metrics
from api.draft_review import install_draft_review
from api.usage import record_response, usage_scope


@pytest.fixture
def clients(tmp_path, monkeypatch):
    """Two independent browser sessions and entirely isolated SQLite files."""
    monkeypatch.setenv('YESTERBOX_SESSIONS_DB', str(tmp_path / 'sessions.sqlite3'))
    monkeypatch.setenv('YESTERBOX_JOBS_DB', str(tmp_path / 'jobs.sqlite3'))
    monkeypatch.setenv('YESTERBOX_USAGE_DB', str(tmp_path / 'usage.sqlite3'))
    monkeypatch.setenv('YESTERBOX_DRAFT_LEDGER_DB', str(tmp_path / 'draft_ledger.sqlite3'))
    monkeypatch.setenv('YESTERBOX_SESSION_SECRET', 'step11c-test-secret-not-for-production-0000000000')
    monkeypatch.setenv('YESTERBOX_MULTIUSER', '1')
    monkeypatch.delenv('YESTERBOX_FRONTEND_ORIGIN', raising=False)
    monkeypatch.setenv('YESTERBOX_ENV', 'development')

    app = FastAPI()
    assert install_web_auth(app)
    install_tenant_api(app)
    install_metrics(app)
    install_draft_review(app)

    @app.post('/__test_only__/login/{identity}')
    def synthetic_login(identity: str, request: Request):
        assert identity in ('user-a', 'user-b')
        sid, csrf = session_store.issue(identity)
        request.session.clear()
        request.session['sid'] = sid
        request.session['csrf'] = csrf
        return {'ok': True}

    with TestClient(app) as a, TestClient(app) as b:
        yield a, b


def login(client, identity):
    assert client.post('/__test_only__/login/' + identity).status_code == 200
    response = client.get('/auth/csrf')
    assert response.status_code == 200
    return {'X-CSRF-Token': response.json()['csrf_token']}


def test_anonymous_account_endpoints_reject_access(clients):
    a, _ = clients
    for path in ('/api/v2/jobs', '/api/v2/metrics', '/api/v2/drafts', '/api/v2/drafts/history'):
        assert a.get(path).status_code == 401, path
    assert a.post('/api/v2/drafts/save', json={
        'message_id': '18abcdef0123456', 'body': 'Test', 'approved': True
    }).status_code == 401


def test_cross_account_job_history_and_job_id_are_isolated(clients):
    a, b = clients
    job_a = create_job(owner_id='user-a')['id']
    job_b = create_job(owner_id='user-b')['id']
    login(a, 'user-a')
    login(b, 'user-b')

    assert a.get('/api/v2/jobs/' + job_a).status_code == 200
    assert a.get('/api/v2/jobs/' + job_b).status_code == 404
    assert b.get('/api/v2/jobs/' + job_a).status_code == 404
    assert b.get('/api/v2/jobs/' + job_b).status_code == 200
    assert [j['id'] for j in a.get('/api/v2/jobs').json()['jobs']] == [job_a]
    assert [j['id'] for j in b.get('/api/v2/jobs').json()['jobs']] == [job_b]

    spoof = a.get('/api/v2/jobs/' + job_b + '?user_id=user-b', headers={
        'X-User-ID': 'user-b', 'X-API-Key': 'user-b',
    })
    assert spoof.status_code == 404


def test_metrics_do_not_mix_jobs_or_openai_usage(clients):
    a, b = clients
    create_job(owner_id='user-a')
    create_job(owner_id='user-b')
    login(a, 'user-a')
    login(b, 'user-b')
    response = SimpleNamespace(model='test-model', usage=SimpleNamespace(
        prompt_tokens=7, completion_tokens=3))
    with usage_scope('user-a', operation='assessment'):
        assert record_response(response)
    with usage_scope('user-b', operation='assessment'):
        assert record_response(response)
        assert record_response(response)

    metrics_a = a.get('/api/v2/metrics')
    metrics_b = b.get('/api/v2/metrics')
    assert metrics_a.status_code == metrics_b.status_code == 200
    ma, mb = metrics_a.json(), metrics_b.json()
    assert ma['sample_size'] == 1
    assert mb['sample_size'] == 1
    assert ma['token_usage']['calls'] == 1
    assert mb['token_usage']['calls'] == 2
    assert ma['token_usage']['prompt_tokens'] == 7
    assert mb['token_usage']['prompt_tokens'] == 14
    assert 'user-b' not in metrics_a.text
    assert 'user-a' not in metrics_b.text


def test_draft_save_denies_missing_csrf_and_missing_approval(clients):
    a, _ = clients
    csrf_headers = login(a, 'user-a')
    payload = {'message_id': '18abcdef0123456', 'body': 'Test reply', 'approved': False}
    # No Gmail account connection required: these decisions happen first.
    assert a.post('/api/v2/drafts/save', json=payload).status_code == 403
    assert a.post('/api/v2/drafts/save', json=payload, headers=csrf_headers).status_code == 400
    payload['approved'] = True
    assert a.post('/api/v2/drafts/save', json=payload, headers={
        **csrf_headers, 'Origin': 'http://attacker.example',
    }).status_code == 403
    assert a.post('/api/v2/drafts/preview', json={'message_id': payload['message_id']}).status_code == 403


def test_csrf_tokens_cannot_be_reused_across_sessions(clients):
    a, b = clients
    a_headers = login(a, 'user-a')
    login(b, 'user-b')
    body = {'message_id': '18abcdef0123456', 'body': 'Test reply', 'approved': False}
    assert b.post('/api/v2/drafts/save', json=body, headers=a_headers).status_code == 403


def test_logout_revokes_session_and_rejects_missing_csrf(clients):
    a, _ = clients
    headers = login(a, 'user-a')
    assert a.post('/auth/logout').status_code == 403
    assert a.post('/auth/logout', headers=headers).status_code == 200
    assert a.get('/auth/me').status_code == 401
    assert a.get('/api/v2/metrics').status_code == 401


def test_legacy_routes_fail_closed_when_multiuser_enabled(monkeypatch):
    # Uses the production dependency's logic, not a synthetic alternate policy.
    from api.main import require_api_key
    from fastapi import HTTPException
    monkeypatch.setenv('YESTERBOX_MULTIUSER', '1')
    monkeypatch.setenv('YESTERBOX_API_KEY', 'a-valid-looking-legacy-key')
    monkeypatch.setenv('YESTERBOX_SESSION_SECRET', 'step11c-test-secret-not-for-production-0000000000')
    with pytest.raises(HTTPException) as error:
        require_api_key(x_api_key='a-valid-looking-legacy-key')
    assert error.value.status_code == 403
