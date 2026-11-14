"""A refused sign-in sends the browser back to the app with a reason code."""

import os
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from api import web_auth
from api.web_auth import AUTH_ERROR_CODES, SignInRefused, install_web_auth
from tests.test_oauth_partial_consent import GMAIL, IDENTITY, run_callback

FRONTEND = "https://app.example.org/"


def client_raising(exc, frontend=FRONTEND):
    """A real app whose /boom route raises `exc`, to exercise the registered handler."""
    app = FastAPI()
    with patch.dict(os.environ, {"YESTERBOX_SESSION_SECRET": "x" * 48}):
        assert install_web_auth(app)

    @app.get("/boom")
    def boom():
        raise exc

    return TestClient(app, follow_redirects=False), frontend


@pytest.mark.parametrize("code", sorted(AUTH_ERROR_CODES))
def test_each_code_redirects_to_the_front_page(code):
    client, frontend = client_raising(SignInRefused(400, "private detail text", code))
    with patch.dict(os.environ, {"YESTERBOX_FRONTEND_URL": frontend}):
        response = client.get("/boom")
    assert response.status_code == 303
    location = urlsplit(response.headers["location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == frontend
    assert parse_qs(location.query) == {"auth_error": [code]}
    assert "private detail text" not in response.headers["location"]


def test_existing_query_is_kept_and_an_old_error_is_replaced():
    url = web_auth._url_with_auth_error("https://app.example.org/?x=1&auth_error=old", "failed")
    assert parse_qs(urlsplit(url).query) == {"x": ["1"], "auth_error": ["failed"]}


def test_unknown_codes_cannot_be_created():
    with pytest.raises(ValueError):
        SignInRefused(400, "x", "<script>alert(1)</script>")


def test_without_a_valid_landing_page_the_plain_error_is_returned():
    client, _ = client_raising(SignInRefused(502, "Google could not be reached.", "google_unreachable"))
    with patch.dict(os.environ, {"YESTERBOX_ENV": "production", "YESTERBOX_FRONTEND_URL": "http://evil.example/"}):
        response = client.get("/boom")
    assert response.status_code == 502
    assert response.json() == {"detail": "Google could not be reached."}


def test_other_http_errors_are_not_redirected():
    client, _ = client_raising(HTTPException(401, "Not authenticated"))
    response = client.get("/boom")
    assert response.status_code == 401


def test_the_handler_logs_the_reason_without_secrets(caplog):
    client, frontend = client_raising(SignInRefused(400, "OAuth state invalid or expired", "expired"))
    with patch.dict(os.environ, {"YESTERBOX_FRONTEND_URL": frontend}), caplog.at_level("WARNING"):
        client.get("/boom?code=SECRET_CODE&state=SECRET_STATE")
    assert "sign_in_refused status=400 code=expired" in caplog.text
    assert "SECRET" not in caplog.text


# What the real callback raises, by cause.
def test_missing_gmail_permission_gets_its_own_code():
    exc, _, _ = run_callback([s for s in IDENTITY + GMAIL if s != GMAIL[0]])
    assert isinstance(exc, SignInRefused) and exc.code == "gmail_permissions"


def test_failed_token_exchange_codes():
    def rejected(**kwargs):
        raise Warning("Scope has changed")

    exc, _, _ = run_callback(IDENTITY + GMAIL, fetch_token=rejected)
    assert isinstance(exc, SignInRefused) and exc.code == "failed"

    from requests.exceptions import ConnectionError as Unreachable

    def unreachable(**kwargs):
        raise Unreachable("down")

    exc, _, _ = run_callback(IDENTITY + GMAIL, fetch_token=unreachable)
    assert isinstance(exc, SignInRefused) and exc.code == "google_unreachable"


def test_cancelling_on_the_google_screen_is_reported_as_cancelled():
    from types import SimpleNamespace

    request = SimpleNamespace(
        session={"oauth_state": "state"},
        url="http://127.0.0.1:8000/auth/callback?error=access_denied&state=state")
    with patch.object(web_auth.oauth_state_store, "consume",
                      return_value={"nonce": "n", "verifier": "v"}):
        with pytest.raises(SignInRefused) as caught:
            web_auth.callback(request, code=None, state="state", error="access_denied")
    assert caught.value.code == "cancelled"
