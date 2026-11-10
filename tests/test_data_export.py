"""Offline privacy tests: downloads never call Gmail or access another account."""

import json
import sqlite3
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from api import account_store, data_export, draft_ledger, local_drafts, session_store
from api.jobs import create_job, finish_job, claim_next
from api.tenant import install_tenant_api
from api.usage import _db as usage_db


@pytest.fixture
def setup_app(tmp_path, monkeypatch):
    for env, name in (
        ('YESTERBOX_ACCOUNTS_DB', 'accounts.sqlite3'),
        ('YESTERBOX_JOBS_DB', 'jobs.sqlite3'),
        ('YESTERBOX_DRAFT_LEDGER_DB', 'draft_ledger.sqlite3'),
        ('YESTERBOX_SESSIONS_DB', 'sessions.sqlite3'),
        ('YESTERBOX_USAGE_DB', 'usage.sqlite3'),
    ):
        monkeypatch.setenv(env, str(tmp_path / name))
    monkeypatch.setenv('YESTERBOX_TOKEN_ENCRYPTION_KEY', Fernet.generate_key().decode())
    alice = account_store.get_or_create_user('alice-google-id')
    bob = account_store.get_or_create_user('bob-google-id')
    account_store.store_credentials(alice, '{"refresh_token":"DO_NOT_EXPORT_SECRET_ALICE"}')
    account_store.store_credentials(bob, '{"refresh_token":"DO_NOT_EXPORT_SECRET_BOB"}')
    ja = create_job(owner_id=alice)['id']
    jb = create_job(owner_id=bob)['id']
    ident, token, owner = claim_next(with_token=True, owner_mode='tenant')
    assert ident == ja and owner == alice
    finish_job(ident, claim_token=token, result={
        'account': 'alice@example.invalid', 'assessments': [
            {'message_id': 'alice-message', 'summary': 'Alice summary'},
        ],
    })
    local_drafts.replace_generated(alice, 'alice-message', 'alice@example.invalid', 'Re: hello', 'Alice personal draft')
    local_drafts.replace_generated(bob, 'bob-message', 'bob@example.invalid', 'Re: private', 'BOB PRIVATE DRAFT')
    op = draft_ledger.reserve(alice, 'alice-thread', 'alice-message')
    assert op
    draft_ledger.mark_saved(alice, 'alice-thread', op, 'gmail-draft-alice')
    with usage_db() as con:
        con.execute('''INSERT INTO openai_usage
            (id,owner_id,operation,job_id,model,recorded_at,prompt_tokens,completion_tokens,estimated_usd)
            VALUES (?,?,?,?,?,?,?,?,?)''', ('usage-alice', alice, 'assessment', ja, 'model-x', '2026-01-01', 10, 4, '0.0001'))
        con.execute('''INSERT INTO openai_usage
            (id,owner_id,operation,job_id,model,recorded_at,prompt_tokens,completion_tokens,estimated_usd)
            VALUES (?,?,?,?,?,?,?,?,?)''', ('usage-bob', bob, 'assessment', jb, 'model-x', '2026-01-01', 50, 20, '0.001'))
        con.execute('''CREATE TABLE ai_budget_reservations (
            id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, created_at TEXT NOT NULL,
            reserved_usd TEXT NOT NULL, state TEXT NOT NULL)''')
        con.execute("INSERT INTO ai_budget_reservations VALUES (?,?,?,?,?)", ('r1', alice, '2026-01-01', '1.0', 'reserved'))
    with sqlite3.connect(tmp_path / 'draft_ledger.sqlite3') as con:
        con.execute('''CREATE TABLE security_events (id TEXT, secret TEXT)''')
        con.execute("INSERT INTO security_events VALUES ('global', 'GLOBAL SECRET MUST NOT EXPORT')")
    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key='dummy' * 15)
    install_tenant_api(app)

    @app.post('/test-login/{who}')
    def login(who: str, request: Request):
        who_id = {'alice': alice, 'bob': bob}[who]
        sid, csrf = session_store.issue(who_id)
        request.session['sid'] = sid
        request.session['csrf'] = csrf
        return {'csrf': csrf}

    with TestClient(app) as client:
        yield client, alice, bob, tmp_path


def _auth(client, who='alice'):
    return client.post('/test-login/' + who).json()['csrf']


def _export(client, csrf):
    return client.post('/api/v2/account/export', headers={'X-CSRF-Token': csrf})


def test_auth_and_csrf_are_required(setup_app):
    client, *_ = setup_app
    assert client.post('/api/v2/account/export').status_code == 401
    csrf = _auth(client)
    assert client.post('/api/v2/account/export').status_code == 403
    assert client.post('/api/v2/account/export', headers={
        'X-CSRF-Token': csrf, 'Origin': 'https://evil.invalid',
    }).status_code == 403
    assert _export(client, csrf).status_code == 200


def test_export_owner_scope_and_secret_exclusions(setup_app):
    client, alice, bob, directory = setup_app
    csrf = _auth(client, 'alice')
    response = _export(client, csrf)
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store, private'
    assert 'attachment' in response.headers['content-disposition']
    assert 'json' in response.headers['content-type']
    data = response.json()
    assert data['schema_version'] == 1
    assert data['account'] == {'id': alice, 'google_sub': 'alice-google-id'}
    assert data['working_replies'][0]['body'] == 'Alice personal draft'
    assert data['gmail_draft_approvals'][0]['draft_id'] == 'gmail-draft-alice'
    assert data['assessment_jobs'][0]['result']['assessments'][0]['summary'] == 'Alice summary'
    assert data['ai_usage'][0]['id'] == 'usage-alice'
    assert data['ai_budget_reservations'][0]['reserved_usd'] == '1.0'
    assert len(data['browser_session_activity']) == 1
    assert set(data['browser_session_activity'][0]) == {'created_at', 'last_seen', 'expires_at'}
    serialized = response.text
    for secret in ['DO_NOT_EXPORT_SECRET_ALICE', 'DO_NOT_EXPORT_SECRET_BOB',
                   'GLOBAL SECRET MUST NOT EXPORT', 'BOB PRIVATE DRAFT',
                   'usage-bob', 'bob-google-id', 'refresh_token',
                   'token_hash', 'csrf_hash', 'encrypted_payload', 'claim_token']:
        assert secret not in serialized
    # Read-only export must not remove any credentials or working replies.
    assert account_store.load_credentials(alice) is not None
    assert local_drafts.load(alice, 'alice-message')['body'] == 'Alice personal draft'
    _auth(client, 'bob')
    # An earlier user's CSRF token cannot be replayed after switching accounts.
    assert _export(client, csrf).status_code == 403


def test_other_user_only_sees_own_data(setup_app):
    client, alice, bob, _ = setup_app
    csrf = _auth(client, 'bob')
    result = _export(client, csrf).json()
    assert result['account']['id'] == bob
    assert result['working_replies'][0]['body'] == 'BOB PRIVATE DRAFT'
    assert 'Alice personal draft' not in json.dumps(result)
    assert 'usage-alice' not in json.dumps(result)


def test_oversized_record_count_fails_without_partial_export(setup_app, monkeypatch):
    client, alice, _, _ = setup_app
    monkeypatch.setattr(data_export, 'MAX_ROWS_PER_TABLE', 0)
    csrf = _auth(client)
    response = _export(client, csrf)
    assert response.status_code == 413
    assert 'Alice personal draft' not in response.text


def test_oversized_byte_count_fails_without_partial_export(setup_app, monkeypatch):
    client, alice, _, _ = setup_app
    monkeypatch.setattr(data_export, 'MAX_EXPORT_BYTES', 20)
    csrf = _auth(client)
    response = _export(client, csrf)
    assert response.status_code == 413
    assert 'Alice personal draft' not in response.text


def test_unreadable_draft_does_not_return_partial_export(setup_app, monkeypatch):
    client, alice, _, _ = setup_app
    csrf = _auth(client)
    monkeypatch.setenv('YESTERBOX_TOKEN_ENCRYPTION_KEY', Fernet.generate_key().decode())
    response = _export(client, csrf)
    assert response.status_code == 503
    assert 'Alice personal draft' not in response.text


def test_export_without_connected_google_account(setup_app):
    client, alice, _, _ = setup_app
    account_store.disconnect_google(alice)
    csrf = _auth(client)
    response = _export(client, csrf)
    assert response.status_code == 200
    assert response.json()['working_replies'][0]['body'] == 'Alice personal draft'
