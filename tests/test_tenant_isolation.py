"""Offline isolation tests. No real Gmail, Google, or LLM requests."""
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware
from api import session_store

from api.jobs import create_job, get_owned_job, list_owned_jobs, claim_next
from api.tenant import install_tenant_api
from api.worker import run_once

@pytest.fixture
def isolated(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        monkeypatch.setenv('YESTERBOX_JOBS_DB', str(Path(tmp)/'jobs.sqlite3'))
        monkeypatch.setenv('YESTERBOX_SESSIONS_DB', str(Path(tmp)/'sessions.sqlite3'))
        app = FastAPI()
        app.add_middleware(SessionMiddleware, secret_key='x'*48)
        install_tenant_api(app)
        @app.post('/test-session/{identity}')
        def session(identity: str, request: Request):
            sid, csrf = session_store.issue(identity)
            request.session['sid'] = sid
            request.session['csrf'] = csrf
            return {'ok': True, 'csrf_token': csrf}
        yield TestClient(app)

def test_anonymous_forbidden(isolated):
    assert isolated.get('/api/v2/jobs').status_code == 401
    assert isolated.get('/api/v2/inbox').status_code == 401
    assert isolated.post('/api/v2/jobs/assessments').status_code == 401

def test_owners_cannot_read_other_jobs_or_legacy(isolated):
    a = create_job(owner_id='a')['id']
    b = create_job(owner_id='b')['id']
    legacy = create_job()['id']
    isolated.post('/test-session/a')
    assert isolated.get('/api/v2/jobs/'+a).status_code == 200
    assert isolated.get('/api/v2/jobs/'+b).status_code == 404
    assert isolated.get('/api/v2/jobs/'+legacy).status_code == 404
    assert [r['id'] for r in isolated.get('/api/v2/jobs').json()['jobs']] == [a]
    isolated.post('/test-session/b')
    assert isolated.get('/api/v2/jobs/'+a).status_code == 404
    assert [r['id'] for r in isolated.get('/api/v2/jobs').json()['jobs']] == [b]

def test_spoofing_header_and_query_does_not_grant_access(isolated):
    ident = create_job(owner_id='victim')['id']
    isolated.post('/test-session/attacker')
    response = isolated.get(f'/api/v2/jobs/{ident}?user_id=victim', headers={'X-User-ID':'victim','X-API-Key':'whatever'})
    assert response.status_code == 404

def test_tenant_enqueue_requires_connection(isolated):
    csrf = isolated.post('/test-session/a').json()['csrf_token']
    with patch('api.tenant.user_gmail_service', side_effect=Exception('not configured')):
        with pytest.raises(Exception):
            isolated.post('/api/v2/jobs/assessments', headers={'X-CSRF-Token': csrf})
    with patch('api.tenant.user_gmail_service', return_value=object()):
        response = isolated.post('/api/v2/jobs/assessments', headers={'X-CSRF-Token': csrf})
    assert response.status_code == 202
    ident = response.json()['id']
    assert get_owned_job(ident, 'a')['owner_id'] == 'a'
    assert get_owned_job(ident, 'b') is None

def test_worker_modes_separated(isolated):
    tenant_id = create_job(owner_id='a')['id']
    assert run_once(lambda: {}, owner_mode='legacy') is None
    assert run_once(lambda: {'count':1}, owner_mode='tenant') == tenant_id
    assert get_owned_job(tenant_id, 'a')['result'] == {'count':1}
    legacy = create_job()['id']
    assert run_once(lambda: {}, owner_mode='tenant') is None
    assert run_once(lambda: {'count':2}, owner_mode='legacy') == legacy
