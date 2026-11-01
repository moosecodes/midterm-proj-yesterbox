
from pathlib import Path
import os
import tempfile

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

BASE_DIR = Path(__file__).resolve().parent

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
]

DEFAULT_TOKEN_FILE = BASE_DIR / "token.json"
DEFAULT_CREDENTIALS_FILE = BASE_DIR / "credentials.json"


def save_token(credentials, token_path):
    """Persist OAuth credentials with owner-only permissions."""
    token_path = Path(token_path)
    token_path.parent.mkdir(parents=True, exist_ok=True)

    fd, temp_name = tempfile.mkstemp(
        dir=token_path.parent,
        prefix=".oauth-",
        suffix=".tmp",
    )

    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(credentials.to_json())

        os.chmod(temp_name, 0o600)
        os.replace(temp_name, token_path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def authenticate_gmail(
    token_path=None,
    credentials_path=None,
    interactive=True,
):
    """Load, refresh, or explicitly authorize Gmail credentials."""
    token_path = Path(token_path or DEFAULT_TOKEN_FILE)
    credentials_path = Path(
        credentials_path or DEFAULT_CREDENTIALS_FILE
    )

    creds = None

    if token_path.exists():
        creds = Credentials.from_authorized_user_file(
            str(token_path), SCOPES
        )

    if creds and creds.valid:
        return creds

    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            save_token(creds, token_path)
            return creds
        except RefreshError:
            creds = None

    if not interactive:
        raise RuntimeError(
            "Gmail authorization required. "
            "Interactive authentication is disabled."
        )

    flow = InstalledAppFlow.from_client_secrets_file(
        str(credentials_path), SCOPES
    )
    creds = flow.run_local_server(port=0)

    save_token(creds, token_path)
    return creds


def create_gmail_service(credentials):
    """Create a Gmail API client without interactive authentication."""
    return build(
        "gmail",
        "v1",
        credentials=credentials,
        cache_discovery=False,
    )


def get_gmail_service(
    token_path=None,
    credentials_path=None,
    interactive=True,
):
    """Explicitly authenticate and construct a Gmail client."""
    credentials = authenticate_gmail(
        token_path=token_path,
        credentials_path=credentials_path,
        interactive=interactive,
    )
    return create_gmail_service(credentials)


def get_gmail_profile(service):
    """Return the authenticated Gmail account profile."""
    return service.users().getProfile(userId="me").execute()


# Temporary compatibility for existing CLI modules.
# Remove after callers migrate to get_gmail_service().
_legacy_service = None
_legacy_profile = None


def __getattr__(name):
    global _legacy_service, _legacy_profile

    if name not in {"service", "profile"}:
        raise AttributeError(
            f"module {__name__!r} has no attribute {name!r}"
        )

    if _legacy_service is None:
        _legacy_service = get_gmail_service()

    if name == "service":
        return _legacy_service

    if _legacy_profile is None:
        _legacy_profile = get_gmail_profile(_legacy_service)

    return _legacy_profile
