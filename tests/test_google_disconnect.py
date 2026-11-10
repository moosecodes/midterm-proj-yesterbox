"""Offline Google disconnect tests: no real Google or Gmail requests."""
import json
from unittest.mock import patch
from urllib.error import URLError
from urllib.parse import parse_qs

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from api import account_store, google_disconnect, session_store
from api.jobs import cancel_owned_jobs, claim_next, create_job, finish_job, get_owned_job, retry_job, recover_stale
from api.tenant import install_tenant_api


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    monkeypatch.setenv('YESTERBOX_ACCOUNTS_DB', str(tmp_path / 'accounts.sqlite3'))
    monkeypatch.setenv('YESTERBOX_JOBS_DB', str(tmp_path / 'jobs.sqlite3'))
    monkeypatch.setenv('YESTERBOX_SESSIONS_DB', str(tmp_path / 'sessions.sqlite3'))
    monkeypatch.setenv('YESTERBOX_TOKEN_ENCRYPTION_KEY', Fernet.generate_key().decode())
    alice = account_store.get_or_create_user('alice')
    bob = account_store.get_or_create_user('bob')
    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key='session-key-' * 5)
    install_tenant_api(app)

    @app.post('/test-login/{who}')
    def login(who: str, request: Request):
        sid, csrf = session_store.issue({'alice': alice, 'bob': bob}[who])
        request.session['sid'] = sid
        request.session['csrf'] = csrf
        return {'csrf_token': csrf}

    with TestClient(app) as client:
        yield client, alice, bob


def _login(client, who='alice'):
    return client.post('/test-login/' + who).json()['csrf_token']


def _disconnect(client, csrf, confirm='DISCONNECT'):
    return client.post('/api/v2/account/disconnect-google',
                       json={'confirm': confirm}, headers={'X-CSRF-Token': csrf})


def _tokens(user, *, refresh='TEST_REFRESH_SECRET'):
    account_store.store_credentials(user, json.dumps({'refresh_token': refresh, 'token': 'TEST_ACCESS_SECRET'}))


def test_unauthenticated_and_csrf_and_confirmation_required(ctx):
    client, alice, bob = ctx
    _tokens(alice)
    assert client.post('/api/v2/account/disconnect-google', json={'confirm': 'DISCONNECT'}).status_code == 401
    csrf = _login(client)
    assert client.post('/api/v2/account/disconnect-google', json={'confirm': 'DISCONNECT'}).status_code == 403
    assert client.post('/api/v2/account/disconnect-google', json={'confirm': 'DISCONNECT'},
                       headers={'X-CSRF-Token': csrf, 'Origin': 'https://evil.invalid'}).status_code == 403
    assert _disconnect(client, csrf, 'yes').status_code == 422
    assert account_store.load_credentials(alice) is not None


def test_owner_isolation_session_revocation_and_fixed_token_endpoint(ctx, monkeypatch):
    client, alice, bob = ctx
    _tokens(alice)
    _tokens(bob, refresh='BOB_REFRESH_SECRET')
    alice_job = create_job(owner_id=alice)['id']
    bob_job = create_job(owner_id=bob)['id']
    captured = []

    class OkResponse:
        status = 200
        def __enter__(self): return self
        def __exit__(self, exc_type, exc, tb): return False

    def fake_urlopen(request, *, timeout):
        captured.append((request, timeout))
        return OkResponse()

    monkeypatch.setattr(google_disconnect, 'urlopen', fake_urlopen)
    csrf = _login(client)
    second_sid, _ = session_store.issue(alice)
    response = _disconnect(client, csrf)
    assert response.status_code == 200
    result = response.json()
    assert result == {'connected': False, 'google_revocation': 'confirmed', 'cancelled_jobs': 1}
    assert 'TEST_REFRESH_SECRET' not in response.text
    assert account_store.load_credentials(alice) is None
    assert account_store.get_or_create_user('alice') == alice  # account history retained
    assert account_store.load_credentials(bob) is not None
    assert get_owned_job(alice_job, alice)['error_code'] == 'google_disconnected'
    assert get_owned_job(bob_job, bob)['status'] == 'queued'
    assert session_store.resolve(second_sid) is None
    assert client.get('/api/v2/jobs').status_code == 401
    assert len(captured) == 1
    request, timeout = captured[0]
    assert request.full_url == 'https://oauth2.googleapis.com/revoke'
    assert request.get_method() == 'POST'
    assert request.get_header('Content-type') == 'application/x-www-form-urlencoded'
    assert parse_qs(request.data.decode()) == {'token': ['TEST_REFRESH_SECRET']}
    assert timeout == 5


def test_google_network_failure_still_disconnects_locally(ctx, monkeypatch):
    client, alice, bob = ctx
    _tokens(alice)
    def fail(*args, **kwargs):
        raise URLError('synthetic network error')
    monkeypatch.setattr(google_disconnect, 'urlopen', fail)
    csrf = _login(client)
    response = _disconnect(client, csrf)
    assert response.status_code == 200
    assert response.json()['google_revocation'] == 'unverified'
    assert 'TEST_REFRESH_SECRET' not in response.text
    assert account_store.load_credentials(alice) is None
    assert client.get('/api/v2/jobs').status_code == 401


def test_missing_or_unreadable_credentials_allow_local_disconnect(ctx, monkeypatch):
    client, alice, bob = ctx
    assert google_disconnect.disconnect_account(alice)['google_revocation'] == 'not_applicable'
    _tokens(alice)
    monkeypatch.setenv('YESTERBOX_TOKEN_ENCRYPTION_KEY', Fernet.generate_key().decode())
    csrf = _login(client)
    with patch.object(google_disconnect, '_revoke_google_token', side_effect=AssertionError('must not call')):
        response = _disconnect(client, csrf)
    assert response.status_code == 200
    assert response.json()['google_revocation'] == 'unverified'
    assert account_store.load_credentials(alice) is None


def test_cancelled_running_worker_result_is_fenced(ctx):
    _, alice, bob = ctx
    work_id = create_job(owner_id=alice)['id']
    claimed_id, token, owner = claim_next(with_token=True, owner_mode='tenant')
    assert claimed_id == work_id and owner == alice
    assert cancel_owned_jobs(alice) == 1
    assert get_owned_job(work_id, alice)['error_code'] == 'google_disconnected'
    with pytest.raises(ValueError, match='lease was lost'):
        finish_job(work_id, result={'sensitive': 'reply'}, claim_token=token)
    with pytest.raises(ValueError, match='lease was lost'):
        retry_job(work_id, claim_token=token)
    assert recover_stale() == 0
    assert get_owned_job(work_id, alice)['result'] is None


def test_reconnect_preserves_existing_account_identity(ctx, monkeypatch):
    client, alice, bob = ctx
    _tokens(alice)
    monkeypatch.setattr(google_disconnect, '_revoke_google_token', lambda *_: True)
    csrf = _login(client)
    assert _disconnect(client, csrf).status_code == 200
    assert account_store.get_or_create_user('alice') == alice
    # Reauthorization can store a fresh grant, no account-history reset.
    account_store.store_credentials(alice, '{"refresh_token":"NEW_GRANT"}')
    assert 'NEW_GRANT' in account_store.load_credentials(alice)
    assert account_store.load_credentials(bob) is None
