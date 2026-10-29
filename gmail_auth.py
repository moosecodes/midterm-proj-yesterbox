from google.auth.exceptions import RefreshError
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials

from google_auth_oauthlib.flow import InstalledAppFlow  # type: ignore[import-untyped]
from googleapiclient.discovery import build  # type: ignore[import-untyped]

BASE_DIR = Path(__file__).resolve().parent

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
]

token_file = BASE_DIR / "token.json"
credentials_file = BASE_DIR / "credentials.json"

creds = None

if token_file.exists():
    creds = Credentials.from_authorized_user_file(
        str(token_file), SCOPES
    )

if not creds or not creds.valid:
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except RefreshError:
            print("OAuth token expired or revoked.")
            print("Reauthentication required.")
            creds = None

    if not creds or not creds.valid:
        flow = InstalledAppFlow.from_client_secrets_file(
            str(credentials_file), SCOPES
        )
        creds = flow.run_local_server(port=0)

    token_file.write_text(creds.to_json())
    token_file.chmod(0o600)

service = build("gmail", "v1", credentials=creds)

# Verify connection — read only, no emails modified
profile = service.users().getProfile(userId="me").execute()  # pylint: disable=no-member

print("Connected to Gmail:", profile["emailAddress"])
