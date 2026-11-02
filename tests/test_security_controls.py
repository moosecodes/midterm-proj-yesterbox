import os
import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from api.security_controls import install_security_controls

@pytest.fixture
def client(monkeypatch):
    with tempfile.TemporaryDirectory() as td:
        monkeypatch.setenv('YESTERBOX_SECURITY_DB', str(Path(td)/'security.db'))
        monkeypatch.setenv('YESTERBOX_AUDIT_SALT', 'x'*48)
        app = FastAPI()
        @app.get('/auth/login')
        def login(): return {'ok': True}
        @app.get('/auth/callback')
        def callback(): return {'ok': True}
        @app.post('/api/v2/jobs/assessments')
        def create(): return {'ok': True}
        @app.get('/unrelated')
        def unrelated(): return {'ok': True}
        install_security_controls(app)
        install_security_controls(app)
        yield TestClient(app), Path(td)/'security.db'

def test_login_limit(client):
    c, _ = client
    for _ in range(10): assert c.get('/auth/login').status_code == 200
    r = c.get('/auth/login')
    assert r.status_code == 429 and r.headers['retry-after'] == '300'

def test_job_limit_is_independent(client):
    c, _ = client
    for _ in range(12): assert c.post('/api/v2/jobs/assessments').status_code == 200
    assert c.post('/api/v2/jobs/assessments').status_code == 429
    assert c.get('/auth/login').status_code == 200

def test_no_query_or_cookie_in_audit(client):
    c, db = client
    c.get('/auth/callback?code=SECRET_CODE&state=SECRET_STATE', cookies={'session':'SECRET_COOKIE'})
    data = db.read_bytes()
    assert b'SECRET_CODE' not in data and b'SECRET_STATE' not in data and b'SECRET_COOKIE' not in data
    with sqlite3.connect(db) as con:
        row=con.execute('select kind,status,actor_hash from security_events').fetchone()
    assert row[0] == 'oauth_callback' and row[1] == 200 and len(row[2]) == 64

def test_no_audit_for_unrelated(client):
    c, db = client
    c.get('/unrelated')
    assert not db.exists()

def test_fail_closed_without_salt(client, monkeypatch):
    c, _ = client
    monkeypatch.delenv('YESTERBOX_AUDIT_SALT', raising=False)
    monkeypatch.delenv('YESTERBOX_SESSION_SECRET', raising=False)
    assert c.get('/auth/login').status_code == 503

def test_window_resets(client):
    c, _ = client
    with patch('api.security_controls.time.time', return_value=30000):
        for _ in range(10): assert c.get('/auth/login').status_code == 200
        assert c.get('/auth/login').status_code == 429
    with patch('api.security_controls.time.time', return_value=30300):
        assert c.get('/auth/login').status_code == 200
