"""Google OAuth web login for the multi-user API.

Identity comes ONLY from a Google-verified ID token, never a request parameter.
Legacy API-key routes are disabled whenever this module is installed.
The signed cookie contains only opaque session and OAuth state references.
"""
import json
import logging
import os
import secrets
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from api.account_store import (
    CredentialDecryptionError, CredentialStoreError,
    get_or_create_user, load_credentials, store_credentials,
)
from api import session_store, oauth_state_store

from api.calendar_scopes import ALL_CALENDAR_SCOPES

LOG = logging.getLogger("yesterbox.web_auth")
router = APIRouter(prefix="/auth", tags=["web-auth"])
SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    *ALL_CALENDAR_SCOPES,
]
# Google lets a user untick individual permissions. Gmail access is what the
# application is for, so sign-in is refused without it. Calendar is optional:
# without it, only availability and calendar holds are unavailable.
REQUIRED_SCOPES = frozenset({
    "openid",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
})


def _frontend_redirect_url():
    """Server-configured landing page; in production only the same-origin root."""
    from api.preflight import DEV_FRONTEND_URL, frontend_redirect_issue

    if os.getenv("YESTERBOX_ENV") == "production" and frontend_redirect_issue():
        raise HTTPException(503, "Production frontend redirect is not configured safely")
    return os.getenv("YESTERBOX_FRONTEND_URL", DEV_FRONTEND_URL)


def _configuration():
    client_file = os.getenv("YESTERBOX_GOOGLE_WEB_CLIENT_FILE", "credentials-web.json")
    redirect_uri = os.getenv("YESTERBOX_GOOGLE_REDIRECT_URI", "http://127.0.0.1:8000/auth/callback")
    if not Path(client_file).is_file():
        raise HTTPException(503, "Google web login is not configured")
    if os.getenv("YESTERBOX_ENV") == "production" and not redirect_uri.startswith("https://"):
        raise HTTPException(503, "Production OAuth redirect must use HTTPS")
    if not redirect_uri.startswith(("http://127.0.0.1:", "http://localhost:", "https://")):
        raise HTTPException(503, "Invalid OAuth redirect configuration")
    return client_file, redirect_uri


def _flow(client_file, redirect_uri, state=None, scopes=None):
    # Lazy import: existing CLI and API routes remain usable without this module.
    from google_auth_oauthlib.flow import Flow
    flow = Flow.from_client_secrets_file(
        client_file, scopes=SCOPES if scopes is None else scopes,
        redirect_uri=redirect_uri, state=state)
    return flow


# Reasons a sign-in can stop, as short codes the front end turns into a message.
# The browser lands on the callback URL, so a bare JSON error page is the wrong
# place to explain these. Only these fixed codes ever reach the address bar;
# nothing from Google or from the request is reflected.
AUTH_ERROR_CODES = frozenset({
    "cancelled", "expired", "gmail_permissions", "google_unreachable",
    "no_refresh_token", "failed", "server_error",
})


class SignInRefused(HTTPException):
    """A sign-in that stops for a reason the user should be told about.

    Raised like any HTTPException (same status and detail, so code that calls
    the route directly is unchanged); the application turns it into a redirect
    to the front page with `?auth_error=<code>`.
    """

    def __init__(self, status_code: int, detail: str, code: str):
        if code not in AUTH_ERROR_CODES:
            raise ValueError("unknown sign-in error code")
        super().__init__(status_code, detail)
        self.code = code


def _url_with_auth_error(url: str, code: str) -> str:
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k != "auth_error"]
    query.append(("auth_error", code))
    return urlunsplit(parts._replace(query=urlencode(query)))


def _sign_in_refused_handler(request: Request, exc: SignInRefused):
    LOG.warning("sign_in_refused status=%s code=%s detail=%s", exc.status_code, exc.code, exc.detail)
    try:
        target = _url_with_auth_error(_frontend_redirect_url(), exc.code)
    except HTTPException:
        # No valid landing page is configured: fall back to the plain error.
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    return RedirectResponse(target, status_code=303)


def _scopes_for_callback(authorization_response):
    """Scopes the token exchange should expect, given what the user granted.

    Google reports the granted scopes on the redirect. The OAuth library raises
    an error when the token's scopes differ from the ones the flow expects, so
    a user who unticked an optional permission must be expected to receive
    fewer scopes. A missing required permission is refused with a clear message.
    No `scope` parameter means nothing was reported: expect everything.
    """
    values = parse_qs(urlsplit(authorization_response).query).get("scope")
    if not values:
        return list(SCOPES)
    granted = set(values[0].split())
    if not REQUIRED_SCOPES.issubset(granted):
        raise SignInRefused(
            400,
            "Yesterbox needs permission to read your Gmail and save drafts. "
            "Sign in again and leave all Gmail permissions ticked.",
            "gmail_permissions",
        )
    return [scope for scope in SCOPES if scope not in ALL_CALENDAR_SCOPES or scope in granted]


def _verified_claims(token, client_id, nonce):
    from google.auth.transport.requests import Request as GoogleRequest
    from google.oauth2.id_token import verify_oauth2_token
    claims = verify_oauth2_token(token, GoogleRequest(), audience=client_id)
    if not claims.get("sub") or claims.get("email_verified") is not True:
        raise ValueError("Unverified identity")
    if claims.get("nonce") != nonce:
        raise ValueError("OAuth nonce mismatch")
    return claims


@router.get("/login")
def login(request: Request):
    if "oauth_state" in request.session:
        # A failed provider round-trip must not prevent a new login indefinitely.
        oauth_state_store.discard(request.session.get("oauth_state"))
        for key in ("oauth_state", "oauth_nonce", "oauth_code_verifier"):
            request.session.pop(key, None)
    client_file, redirect_uri = _configuration()
    flow = _flow(client_file, redirect_uri)
    nonce = secrets.token_urlsafe(32)
    url, state = flow.authorization_url(access_type="offline", prompt="consent", nonce=nonce)
    oauth_state_store.register(state, nonce=nonce, verifier=flow.code_verifier)
    request.session["oauth_state"] = state
    return RedirectResponse(url, status_code=302)


@router.get("/callback")
def callback(request: Request, code: str | None = None, state: str | None = None, error: str | None = None):
    # Resolve the landing page first: a misconfigured server must fail before
    # any sign-in state is consumed or a session is issued.
    frontend_url = _frontend_redirect_url()
    expected_state = request.session.pop("oauth_state", None)
    if not expected_state or not state or not secrets.compare_digest(expected_state, state):
        raise SignInRefused(400, "OAuth state invalid or expired", "expired")
    # The browser cookie alone cannot enforce one-time use across concurrent requests.
    # Consume the hashed state atomically before exchanging the authorization code.
    context = oauth_state_store.consume(state)
    if not context:
        raise SignInRefused(400, "OAuth state expired or already used", "expired")
    nonce, verifier = context["nonce"], context["verifier"]
    if error or not code:
        raise SignInRefused(400, "OAuth authorization was not completed", "cancelled")
    client_file, redirect_uri = _configuration()
    authorization_response = str(request.url)
    flow = _flow(client_file, redirect_uri, state=expected_state,
                 scopes=_scopes_for_callback(authorization_response))
    flow.code_verifier = verifier
    from oauthlib.oauth2 import OAuth2Error
    from requests.exceptions import RequestException
    try:
        flow.fetch_token(authorization_response=authorization_response)
    except RequestException as exc:
        LOG.warning("oauth_token_exchange_unreachable error_type=%s", type(exc).__name__)
        raise SignInRefused(502, "Google could not be reached. Try signing in again.", "google_unreachable") from exc
    except (Warning, OAuth2Error) as exc:
        # Scope mismatches and rejected codes: never echo provider text.
        LOG.warning("oauth_token_exchange_failed error_type=%s", type(exc).__name__)
        raise SignInRefused(400, "Google sign-in could not be completed. Try signing in again.", "failed") from exc
    credentials = flow.credentials
    if not credentials or not getattr(credentials, "id_token", None):
        raise SignInRefused(400, "Google identity token unavailable", "failed")
    try:
        claims = _verified_claims(credentials.id_token, credentials.client_id, nonce)
    except Exception as exc:
        raise SignInRefused(401, "Google identity verification failed", "failed") from exc
    user_id = get_or_create_user(claims["sub"])
    # A consent run may omit a previously-issued refresh token. Preserve it
    # only for this *verified same Google user*, not for a different account.
    # A successful, verified Google consent round-trip is required to recover
    # an unreadable local token. Never erase an unreadable record unless Google
    # issued a NEW refresh token for the same verified Google identity.
    try:
        previous_json = load_credentials(user_id)
    except CredentialDecryptionError:
        if not credentials.refresh_token:
            raise SignInRefused(
                409,
                "Stored Google connection cannot be decrypted. Restore the original "
                "encryption key, or revoke Yesterbox access in Google and sign in again.",
                "server_error",
            )
        previous_json = None
    except CredentialStoreError as exc:
        raise SignInRefused(503, "Google credential storage is not configured correctly", "server_error") from exc

    if not credentials.refresh_token and previous_json:
        from google.oauth2.credentials import Credentials
        try:
            previous = Credentials.from_authorized_user_info(json.loads(previous_json))
            credentials.refresh_token = previous.refresh_token
        except (ValueError, KeyError, TypeError) as exc:
            raise SignInRefused(409, "Stored Google connection is invalid; reconnect Google", "server_error") from exc

    # Refuse to replace a stored token with an access-token-only OAuth response.
    # A short-lived access token alone would make the connection appear healthy
    # temporarily but break all background jobs when it expires.
    if not credentials.refresh_token:
        raise SignInRefused(
            409,
            "Google did not issue a refresh token. Revoke Yesterbox's access in "
            "your Google Account settings, then sign in again.",
            "no_refresh_token",
        )
    try:
        store_credentials(user_id, credentials.to_json())
    except CredentialStoreError as exc:
        raise SignInRefused(503, "Google credential storage is unavailable", "server_error") from exc
    old_sid = request.session.get("sid")
    session_store.revoke(old_sid)
    request.session.clear()
    sid, csrf = session_store.issue(user_id)
    request.session["sid"] = sid
    request.session["csrf"] = csrf
    return RedirectResponse(
        url=frontend_url,
        status_code=303,
    )


@router.get("/me")
def me(request: Request):
    record = session_store.resolve(request.session.get("sid"))
    if not record:
        raise HTTPException(401, "Not authenticated")
    return {"authenticated": True, "user_id": record["user_id"]}


@router.get("/csrf")
def csrf(request: Request):
    """Return a CSRF token to a same-origin authenticated browser client."""
    sid = request.session.get("sid")
    if not session_store.resolve(sid):
        raise HTTPException(401, "Not authenticated")
    # Token is stored separately in the server DB; reuse one per session.
    # It is issued as a secret cookie, protected by SameSite and Origin checking.
    # A stable CSRF token must be available to the client: issue it on login
    # and store it in the signed browser session (not an authentication token).
    token = request.session.get("csrf")
    if not token or not session_store.check_csrf(sid, token):
        raise HTTPException(401, "Session requires login again")
    return {"csrf_token": token}


def require_csrf(request: Request):
    sid = request.session.get("sid")
    if not session_store.resolve(sid):
        raise HTTPException(401, "Not authenticated")
    origin = request.headers.get("origin")

    if origin:
        allowed_origins = {str(request.base_url).rstrip("/")}

        # Permit an explicitly configured React development origin.
        # Production continues to enforce same-origin requests.
        if os.getenv("YESTERBOX_ENV") != "production":
            frontend_origin = os.getenv("YESTERBOX_FRONTEND_ORIGIN")
            if frontend_origin:
                allowed_origins.add(frontend_origin.rstrip("/"))

        if origin not in allowed_origins:
            raise HTTPException(403, "CSRF verification failed")
    if not session_store.check_csrf(sid, request.headers.get("x-csrf-token")):
        raise HTTPException(403, "CSRF verification failed")


@router.post("/logout")
def logout(request: Request):
    require_csrf(request)
    session_store.revoke(request.session.get("sid"))
    request.session.clear()
    return {"authenticated": False}


def install_web_auth(app):
    """Install once, while constructing the FastAPI application.

    The signed cookie carries only opaque handles; the revocable session
    record lives in api.session_store. Production requires HTTPS and secure cookies.
    """
    from starlette.middleware.sessions import SessionMiddleware
    secret = os.getenv("YESTERBOX_SESSION_SECRET")
    # Fail closed on web auth if secret is missing: no guessable session keys.
    if not secret or len(secret) < 32:
        return False
    if os.getenv("YESTERBOX_ENV") == "production":
        if os.getenv("YESTERBOX_COOKIE_SECURE") != "1":
            raise RuntimeError("Production requires secure session cookies")
        if os.getenv("OAUTHLIB_INSECURE_TRANSPORT") == "1":
            raise RuntimeError("Insecure OAuth transport forbidden in production")
        from urllib.parse import urlsplit
        target = urlsplit(os.getenv("YESTERBOX_GOOGLE_REDIRECT_URI", ""))
        if target.scheme != "https" or not target.netloc:
            raise RuntimeError("Production requires HTTPS OAuth redirect URI")
    app.add_middleware(
        SessionMiddleware,
        secret_key=secret,
        https_only=os.getenv("YESTERBOX_COOKIE_SECURE", "0") == "1",
        same_site="lax",
        max_age=3600,
    )
    app.add_exception_handler(SignInRefused, _sign_in_refused_handler)
    app.include_router(router)
    return True
