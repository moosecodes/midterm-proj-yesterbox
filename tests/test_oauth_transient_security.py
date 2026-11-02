"""Offline tests for confidential, single-use OAuth transient context."""
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from api import oauth_state_store as states


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    db = tmp_path / 'states.sqlite3'
    monkeypatch.setenv('YESTERBOX_OAUTH_STATE_DB', str(db))
    monkeypatch.setenv('YESTERBOX_TOKEN_ENCRYPTION_KEY', Fernet.generate_key().decode())
    return db


def register(state, *, now=100):
    states.register(state, nonce='n' * 43, verifier='v' * 64, now=now)


def test_single_use_and_context(isolated):
    register('a' * 48)
    assert states.consume('a' * 48, now=101) == {'nonce': 'n' * 43, 'verifier': 'v' * 64}
    assert states.consume('a' * 48, now=102) is None


def test_state_expiry(isolated):
    register('b' * 48)
    assert states.consume('b' * 48, now=100 + states.STATE_TTL_SECONDS) is None


def test_sensitive_values_not_plaintext_in_db(isolated):
    register('c' * 48)
    raw = isolated.read_bytes()
    assert b'v' * 64 not in raw
    assert b'n' * 43 not in raw
    assert b'c' * 48 not in raw


def test_concurrent_state_consumption_one_wins(isolated):
    register('d' * 48)
    with ThreadPoolExecutor(max_workers=8) as pool:
        values = list(pool.map(lambda _: states.consume('d' * 48, now=101), range(8)))
    assert sum(v is not None for v in values) == 1


def test_wrong_key_fails_closed_and_burns_state(isolated, monkeypatch):
    register('e' * 48)
    monkeypatch.setenv('YESTERBOX_TOKEN_ENCRYPTION_KEY', Fernet.generate_key().decode())
    assert states.consume('e' * 48, now=101) is None
    assert states.consume('e' * 48, now=102) is None


def test_discard_and_invalid_inputs(isolated):
    register('f' * 48)
    states.discard('f' * 48)
    assert states.consume('f' * 48, now=101) is None
    assert states.consume(None) is None
    with pytest.raises(ValueError):
        states.register('short', nonce='n' * 43, verifier='v' * 64)


def test_legacy_state_schema_migrates_and_rejects_old_rows(isolated):
    with sqlite3.connect(isolated) as con:
        con.execute('CREATE TABLE pending_oauth_states (state_digest TEXT PRIMARY KEY, expires_at INTEGER NOT NULL)')
    register('g' * 48)
    assert states.consume('g' * 48, now=101)['nonce'] == 'n' * 43


def test_production_requires_secure_cookie(monkeypatch):
    from fastapi import FastAPI
    from api.web_auth import install_web_auth
    monkeypatch.setenv('YESTERBOX_ENV', 'production')
    monkeypatch.setenv('YESTERBOX_SESSION_SECRET', 'a' * 48)
    monkeypatch.setenv('YESTERBOX_GOOGLE_REDIRECT_URI', 'https://example.org/auth/callback')
    monkeypatch.setenv('YESTERBOX_COOKIE_SECURE', '0')
    with pytest.raises(RuntimeError, match='secure session cookies'):
        install_web_auth(FastAPI())


def test_production_rejects_http_redirect(monkeypatch):
    from fastapi import FastAPI
    from api.web_auth import install_web_auth
    monkeypatch.setenv('YESTERBOX_ENV', 'production')
    monkeypatch.setenv('YESTERBOX_SESSION_SECRET', 'a' * 48)
    monkeypatch.setenv('YESTERBOX_GOOGLE_REDIRECT_URI', 'http://127.0.0.1:8000/auth/callback')
    monkeypatch.setenv('YESTERBOX_COOKIE_SECURE', '1')
    monkeypatch.delenv('OAUTHLIB_INSECURE_TRANSPORT', raising=False)
    with pytest.raises(RuntimeError, match='HTTPS OAuth redirect'):
        install_web_auth(FastAPI())
