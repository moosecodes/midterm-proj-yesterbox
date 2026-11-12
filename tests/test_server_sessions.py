"""Offline Step 9B session isolation and CSRF tests."""
import tempfile
from pathlib import Path
from unittest.mock import patch
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from api import session_store
from api.web_auth import install_web_auth
from api.tenant import install_tenant_api

@pytest.fixture
def client(monkeypatch):
    with tempfile.TemporaryDirectory() as td:
        monkeypatch.setenv('YESTERBOX_SESSIONS_DB', str(Path(td) / 'sessions.sqlite3'))
        monkeypatch.setenv('YESTERBOX_JOBS_DB', str(Path(td) / 'jobs.sqlite3'))
        monkeypatch.setenv('YESTERBOX_SESSION_SECRET', 's'*48)
        app = FastAPI()
        assert install_web_auth(app)
        install_tenant_api(app)
        @app.post('/_test/login')
        def synthetic_login(request: Request):
            sid, csrf = session_store.issue('user-A')
            request.session['sid'] = sid
            request.session['csrf'] = csrf
            return {'ok': True}
        with TestClient(app, follow_redirects=False) as c:
            yield c

def test_anonymous_denied(client):
    assert client.get('/auth/me').status_code == 401
    assert client.get('/auth/csrf').status_code == 401
    assert client.post('/api/v2/jobs/assessments').status_code == 401

def test_login_identity_is_server_side(client):
    assert client.post('/_test/login').status_code == 200
    assert client.get('/auth/me').json()['user_id'] == 'user-A'
    assert client.get('/auth/csrf').json()['csrf_token']

def test_csrf_required_on_job_create_and_logout(client):
    client.post('/_test/login')
    with patch('api.tenant.user_gmail_service', return_value=object()):
        assert client.post('/api/v2/jobs/assessments').status_code == 403
        csrf = client.get('/auth/csrf').json()['csrf_token']
        assert client.post('/api/v2/jobs/assessments', headers={'X-CSRF-Token': csrf, 'Origin':'http://evil.example'}).status_code == 403
        assert client.post('/api/v2/jobs/assessments', headers={'X-CSRF-Token': csrf}).status_code == 202
    assert client.post('/auth/logout').status_code == 403
    assert client.post('/auth/logout', headers={'X-CSRF-Token': csrf}).status_code == 200
    assert client.get('/auth/me').status_code == 401

def test_revocation_and_expiry(monkeypatch):
    with tempfile.TemporaryDirectory() as td:
        monkeypatch.setenv('YESTERBOX_SESSIONS_DB', str(Path(td)/'s.db'))
        sid, csrf = session_store.issue('u', now=1000)
        assert session_store.resolve(sid, now=1010)['user_id'] == 'u'
        assert session_store.check_csrf(sid, csrf, now=1010)
        assert session_store.resolve(sid, now=1010 + session_store.IDLE_SECONDS) is None
        sid2, _ = session_store.issue('u', now=2000)
        session_store.revoke(sid2)
        assert session_store.resolve(sid2, now=2001) is None
        sid3, _ = session_store.issue('u', now=3000)
        assert session_store.resolve(sid3, now=3000 + session_store.ABSOLUTE_SECONDS) is None

def test_user_revocation(monkeypatch):
    with tempfile.TemporaryDirectory() as td:
        monkeypatch.setenv('YESTERBOX_SESSIONS_DB', str(Path(td)/'s.db'))
        a, _ = session_store.issue('a')
        b, _ = session_store.issue('b')
        session_store.revoke_user('a')
        assert session_store.resolve(a) is None
        assert session_store.resolve(b)['user_id'] == 'b'


def test_deletion_capability_is_disabled_unless_server_flag_is_enabled(client, monkeypatch):
    client.post('/_test/login')
    monkeypatch.delenv('YESTERBOX_ENABLE_ACCOUNT_DELETION', raising=False)
    assert client.get('/auth/me').json()['account_deletion_enabled'] is False
    monkeypatch.setenv('YESTERBOX_ENABLE_ACCOUNT_DELETION', '1')
    assert client.get('/auth/me').json()['account_deletion_enabled'] is True
    monkeypatch.setenv('YESTERBOX_ENABLE_ACCOUNT_DELETION', '0')
    assert client.get('/auth/me').json()['account_deletion_enabled'] is False
