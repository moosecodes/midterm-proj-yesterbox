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
        raise HTTPException(409, "Login already in progress")
    client_file, redirect_uri = _configuration()
    flow = _flow(client_file, redirect_uri)
    nonce = secrets.token_urlsafe(32)
    url, state = flow.authorization_url(access_type="offline", prompt="consent", nonce=nonce)
    request.session["oauth_code_verifier"] = flow.code_verifier
    request.session["oauth_state"] = state
    request.session["oauth_nonce"] = nonce
    return RedirectResponse(url, status_code=302)


@router.get("/callback")
def callback(request: Request, code: str | None = None, state: str | None = None, error: str | None = None):
    expected_state = request.session.pop("oauth_state", None)
    nonce = request.session.pop("oauth_nonce", None)
    if not expected_state or not nonce or not state or not secrets.compare_digest(expected_state, state):
        raise HTTPException(400, "OAuth state invalid or expired")
    if error or not code:
        raise HTTPException(400, "OAuth authorization was not completed")
    client_file, redirect_uri = _configuration()
    flow = _flow(client_file, redirect_uri, state=expected_state)
    code_verifier = request.session.get("oauth_code_verifier")

    if not code_verifier:
        raise HTTPException(
            status_code=400,
            detail="OAuth PKCE verifier missing. Restart login.",
        )

    flow.code_verifier = code_verifier

    flow.fetch_token(authorization_response=str(request.url))
    request.session.pop("oauth_code_verifier", None)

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
    request.session.clear()
    request.session["user_id"] = user_id
    return RedirectResponse("/docs", status_code=303)


@router.get("/me")
def me(request: Request):
    user_id = request.session.get("user_id")
    if not user_id:
        raise HTTPException(401, "Not authenticated")
    return {"authenticated": True, "user_id": user_id}


@router.post("/logout")
def logout(request: Request):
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
