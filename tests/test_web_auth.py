"""Isolated tests: no Gmail network calls, no Google token exchanges."""
import os
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
from api.web_auth import install_web_auth


def app_client():
    app = FastAPI()
    with patch.dict(os.environ, {"YESTERBOX_SESSION_SECRET": "x" * 48}):
        assert install_web_auth(app)
    return TestClient(app, follow_redirects=False)


def test_missing_session_secret_does_not_install_routes():
    with patch.dict(os.environ, {}, clear=True):
        app = FastAPI()
        assert install_web_auth(app) is False
        assert not any(r.path == '/auth/login' for r in app.routes)


def test_anonymous_session_denied():
    with app_client() as client:
        response = client.get('/auth/me')
        assert response.status_code == 401


def test_callback_rejects_missing_state_without_google_access():
    # The browser is sent back to the app with a reason code, not a JSON page.
    with app_client() as client:
        response = client.get('/auth/callback?code=fake&state=fake')
        assert response.status_code == 303
        assert response.headers['location'].endswith('?auth_error=expired')


def test_logout_anonymous_rejected():
    with app_client() as client:
        response = client.post('/auth/logout')
        assert response.status_code == 401


def test_login_requires_configured_web_client():
    with app_client() as client:
        with patch.dict(os.environ, {"YESTERBOX_GOOGLE_WEB_CLIENT_FILE": "/definitely/missing/web-client.json"}):
            response = client.get('/auth/login')
        assert response.status_code == 503


def test_verified_claims_rejects_invalid_nonce():
    from api.web_auth import _verified_claims
    import pytest
    pytest.importorskip("google.oauth2.id_token")
    with patch('google.oauth2.id_token.verify_oauth2_token', return_value={"sub":"sub1", "email_verified":True, "nonce":"wrong"}):
        try:
            _verified_claims('fake-token', 'client-id', 'correct')
            assert False, 'should reject mismatched nonce'
        except ValueError:
            pass
