"""Explicit Google disconnect: local access removal and provider revocation.

Never sends Gmail messages, deletes Gmail messages, or deletes Gmail drafts.
"""
import json
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from api.account_store import take_credentials_for_disconnect
from api.assessment_store import clear_owner
from api.jobs import cancel_owned_jobs

GOOGLE_REVOCATION_URL = "https://oauth2.googleapis.com/revoke"


def _revoke_google_token(credentials_json: str) -> bool:
    """POST to Google's fixed revocation endpoint; never log token values."""
    try:
        info = json.loads(credentials_json)
        if not isinstance(info, dict):
            return False
        token = info.get('refresh_token') or info.get('token')
        if not isinstance(token, str) or not token:
            return False
        req = Request(
            GOOGLE_REVOCATION_URL,
            data=urlencode({'token': token}).encode('ascii'),
            headers={'Content-Type': 'application/x-www-form-urlencoded'},
            method='POST',
        )
        with urlopen(req, timeout=5) as response:
            return response.status == 200
    except Exception:
        # Never expose provider error details (which can contain token values).
        # Local disconnection still succeeds; user is told to revoke manually.
        return False


def disconnect_account(user_id: str) -> dict:
    """Remove Gmail access, cancel assessments, then request remote revocation.

    Retains user record, previous job history, local working replies and the
    approval ledger; clears the per-account assessment cache. This is Google disconnection, not deletion of an account.
    """
    cancelled = cancel_owned_jobs(user_id)
    credentials_json, previously_connected = take_credentials_for_disconnect(user_id)
    # Catch jobs enqueued by an in-flight request between the first cancellation
    # and local credential removal.
    cancelled += cancel_owned_jobs(user_id)
    # Cached assessments are derived from the mailbox that was just
    # disconnected and are only useful while it is connected.
    clear_owner(user_id)

    if not previously_connected:
        revocation = 'not_applicable'
    elif credentials_json and _revoke_google_token(credentials_json):
        revocation = 'confirmed'
    else:
        revocation = 'unverified'

    return {
        'connected': False,
        'google_revocation': revocation,
        'cancelled_jobs': cancelled,
    }
