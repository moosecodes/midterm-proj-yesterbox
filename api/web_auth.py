"""Local-development Google OAuth web login.

Identity comes ONLY from a Google-verified ID token, never a request parameter.
This adds a separate web login and does not yet change the legacy API-key routes.
The signed cookie session contains only a user ID and temporary OAuth parameters.
"""
import os
import secrets
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from api.account_store import get_or_create_user, load_credentials, store_credentials
from api import session_store, oauth_state_store

router = APIRouter(prefix="/auth", tags=["web-auth"])
SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
]


def _configuration():
    client_file = os.getenv("YESTERBOX_GOOGLE_WEB_CLIENT_FILE", "credentials-web.json")
    redirect_uri = os.getenv("YESTERBOX_GOOGLE_REDIRECT_URI", "http://127.0.0.1:8000/auth/callback")
    if not Path(client_file).is_file():
        raise HTTPException(503, "Google web login is not configured")
    if not redirect_uri.startswith(("http://127.0.0.1:", "http://localhost:", "https://")):
        raise HTTPException(503, "Invalid OAuth redirect configuration")
    return client_file, redirect_uri


def _flow(client_file, redirect_uri, state=None):
    # Lazy import: existing CLI and API routes remain usable without this module.
    from google_auth_oauthlib.flow import Flow
    flow = Flow.from_client_secrets_file(client_file, scopes=SCOPES, redirect_uri=redirect_uri, state=state)
    return flow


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
    oauth_state_store.register(state)
    request.session["oauth_state"] = state
    request.session["oauth_nonce"] = nonce
    request.session["oauth_code_verifier"] = flow.code_verifier
    return RedirectResponse(url, status_code=302)


@router.get("/callback")
def callback(request: Request, code: str | None = None, state: str | None = None, error: str | None = None):
    expected_state = request.session.pop("oauth_state", None)
    nonce = request.session.pop("oauth_nonce", None)
    verifier = request.session.pop("oauth_code_verifier", None)
    if not expected_state or not nonce or not verifier or not state or not secrets.compare_digest(expected_state, state):
        raise HTTPException(400, "OAuth state invalid or expired")
    # The browser cookie alone cannot enforce one-time use across concurrent requests.
    # Consume the hashed state atomically before exchanging the authorization code.
    if not oauth_state_store.consume(state):
        raise HTTPException(400, "OAuth state expired or already used")
    if error or not code:
        raise HTTPException(400, "OAuth authorization was not completed")
    client_file, redirect_uri = _configuration()
    flow = _flow(client_file, redirect_uri, state=expected_state)
    flow.code_verifier = verifier
    flow.fetch_token(authorization_response=str(request.url))
    credentials = flow.credentials
    if not credentials or not getattr(credentials, "id_token", None):
        raise HTTPException(400, "Google identity token unavailable")
    try:
        claims = _verified_claims(credentials.id_token, credentials.client_id, nonce)
    except Exception as exc:
        raise HTTPException(401, "Google identity verification failed") from exc
    user_id = get_or_create_user(claims["sub"])
    # A consent run may omit a previously-issued refresh token. Preserve it
    # only for this *verified same Google user*, not for a different account.
    previous_json = load_credentials(user_id)
    if not credentials.refresh_token and previous_json:
        from google.oauth2.credentials import Credentials
        previous = Credentials.from_authorized_user_info(__import__('json').loads(previous_json))
        credentials.refresh_token = previous.refresh_token
    store_credentials(user_id, credentials.to_json())
    old_sid = request.session.get("sid")
    session_store.revoke(old_sid)
    request.session.clear()
    sid, csrf = session_store.issue(user_id)
    request.session["sid"] = sid
    request.session["csrf"] = csrf
    return RedirectResponse("/docs", status_code=303)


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
        from urllib.parse import urlsplit
        # Local dev: allow exact same-origin only; no wildcard origins.
        target = urlsplit(str(request.base_url))
        source = urlsplit(origin)
        if (source.scheme, source.netloc) != (target.scheme, target.netloc):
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

    For production: use HTTPS, secure cookies and a revocable server-side
    session store; do not use this development cookie session in production.
    """
    from starlette.middleware.sessions import SessionMiddleware
    secret = os.getenv("YESTERBOX_SESSION_SECRET")
    # Fail closed on web auth if secret is missing: no guessable session keys.
    if not secret or len(secret) < 32:
        return False
    app.add_middleware(
        SessionMiddleware,
        secret_key=secret,
        https_only=os.getenv("YESTERBOX_COOKIE_SECURE", "0") == "1",
        same_site="lax",
        max_age=3600,
    )
    app.include_router(router)
    return True
