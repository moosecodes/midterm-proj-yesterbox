"""Google lets users untick permissions; the callback must not crash on that."""

import json
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import quote

import pytest
from fastapi import HTTPException
from oauthlib.oauth2 import InvalidGrantError
from oauthlib.oauth2.rfc6749.parameters import parse_token_response
from requests.exceptions import ConnectionError as RequestsConnectionError

from api import web_auth
from api.calendar_scopes import ALL_CALENDAR_SCOPES as CALENDAR_SCOPES

GMAIL = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
]
IDENTITY = ["openid", "https://www.googleapis.com/auth/userinfo.email",
            "https://www.googleapis.com/auth/userinfo.profile"]


def run_callback(granted=None, fetch_token=None):
    """Run the callback with Google mocked; returns (status, saved, scopes_used)."""
    seen = {}
    credentials = SimpleNamespace(
        refresh_token="refresh", id_token="synthetic-id-token", client_id="client",
        to_json=lambda: '{"refresh_token":"synthetic"}')

    def fake_flow(client_file, redirect_uri, state=None, scopes=None):
        seen["scopes"] = scopes
        return SimpleNamespace(
            code_verifier=None, credentials=credentials,
            fetch_token=fetch_token or (lambda **kwargs: seen.setdefault("exchanged", True)))

    url = "http://127.0.0.1:8000/auth/callback?code=fake&state=state"
    if granted is not None:
        url += "&scope=" + quote(" ".join(granted))
    request = SimpleNamespace(session={"oauth_state": "state"}, url=url)
    with (patch.object(web_auth.oauth_state_store, "consume",
                       return_value={"nonce": "nonce", "verifier": "verifier"}),
          patch.object(web_auth, "_configuration",
                       return_value=("client.json", "http://127.0.0.1:8000/auth/callback")),
          patch.object(web_auth, "_flow", side_effect=fake_flow),
          patch.object(web_auth, "_verified_claims", return_value={"sub": "verified-sub"}),
          patch.object(web_auth, "get_or_create_user", return_value="verified-user"),
          patch.object(web_auth, "load_credentials", return_value=None),
          patch.object(web_auth, "store_credentials") as save,
          patch.object(web_auth.session_store, "revoke"),
          patch.object(web_auth.session_store, "issue", return_value=("sid", "csrf"))):
        try:
            response = web_auth.callback(request, code="fake", state="state")
            return response.status_code, save.call_count, seen
        except HTTPException as exc:
            return exc, save.call_count, seen


def test_everything_granted_expects_every_scope():
    status, saved, seen = run_callback(IDENTITY + GMAIL + CALENDAR_SCOPES)
    assert (status, saved) == (303, 1)
    assert seen["scopes"] == web_auth.SCOPES


def test_no_scope_parameter_keeps_the_old_behaviour():
    status, saved, seen = run_callback(None)
    assert (status, saved) == (303, 1)
    assert seen["scopes"] == web_auth.SCOPES


def test_unticking_calendar_still_signs_in_and_expects_fewer_scopes():
    status, saved, seen = run_callback(IDENTITY + GMAIL)
    assert (status, saved) == (303, 1)
    assert seen["scopes"] == [s for s in web_auth.SCOPES if s not in CALENDAR_SCOPES]


def test_unticking_one_calendar_scope_keeps_the_other():
    status, saved, seen = run_callback(IDENTITY + GMAIL + CALENDAR_SCOPES[:1])
    assert (status, saved) == (303, 1)
    assert CALENDAR_SCOPES[0] in seen["scopes"]
    assert CALENDAR_SCOPES[1] not in seen["scopes"]


@pytest.mark.parametrize("missing", GMAIL)
def test_missing_gmail_permission_is_refused_before_any_exchange(missing):
    granted = [s for s in IDENTITY + GMAIL + CALENDAR_SCOPES if s != missing]
    exc, saved, seen = run_callback(granted)
    assert exc.status_code == 400 and "Gmail" in exc.detail
    assert saved == 0 and "exchanged" not in seen


def test_scope_mismatch_from_the_library_is_a_400_not_a_crash():
    def raises(**kwargs):
        raise Warning('Scope has changed from "a" to "b" secret-detail')
    exc, saved, _ = run_callback(IDENTITY + GMAIL + CALENDAR_SCOPES, fetch_token=raises)
    assert exc.status_code == 400 and saved == 0
    assert "secret-detail" not in exc.detail


def test_rejected_code_is_a_400():
    def raises(**kwargs):
        raise InvalidGrantError()
    exc, saved, _ = run_callback(None, fetch_token=raises)
    assert exc.status_code == 400 and saved == 0


def test_unreachable_google_is_a_502():
    def raises(**kwargs):
        raise RequestsConnectionError("down")
    exc, saved, _ = run_callback(None, fetch_token=raises)
    assert exc.status_code == 502 and saved == 0


def test_the_library_really_accepts_a_reduced_scope_set_and_rejects_a_mismatch():
    """The premise of the fix, checked against the real OAuth library."""
    requested = web_auth.SCOPES
    reduced = [s for s in requested if s not in CALENDAR_SCOPES]
    body = json.dumps({"access_token": "a", "token_type": "Bearer", "expires_in": 3600,
                       "scope": " ".join(reduced)})
    with patch.dict("os.environ", clear=False) as env:
        env.pop("OAUTHLIB_RELAX_TOKEN_SCOPE", None)
        assert parse_token_response(body, scope=reduced)["access_token"] == "a"
        with pytest.raises(Warning):
            parse_token_response(body, scope=requested)


def test_real_flow_object_carries_the_reduced_scopes(tmp_path):
    client = tmp_path / "client.json"
    client.write_text(json.dumps({"web": {
        "client_id": "id.apps.googleusercontent.com", "client_secret": "synthetic",
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "redirect_uris": ["http://127.0.0.1:8000/auth/callback"]}}))
    reduced = [s for s in web_auth.SCOPES if s not in CALENDAR_SCOPES]
    flow = web_auth._flow(str(client), "http://127.0.0.1:8000/auth/callback", scopes=reduced)
    assert list(flow.oauth2session.scope) == reduced
    default = web_auth._flow(str(client), "http://127.0.0.1:8000/auth/callback")
    assert list(default.oauth2session.scope) == web_auth.SCOPES
