"""Offline OAuth recovery tests; identities and credentials are synthetic."""
import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException

from api import account_store, tenant, web_auth


def test_unreadable_token_has_distinct_exception(tmp_path):
    db = str(tmp_path / 'accounts.sqlite3')
    initial_key = Fernet.generate_key().decode()
    with patch.dict(os.environ, {'YESTERBOX_ACCOUNTS_DB': db, 'YESTERBOX_TOKEN_ENCRYPTION_KEY': initial_key}):
        user = account_store.get_or_create_user('synthetic-user')
        account_store.store_credentials(user, '{"refresh_token":"synthetic"}')
        with patch.dict(os.environ, {'YESTERBOX_TOKEN_ENCRYPTION_KEY': Fernet.generate_key().decode()}):
            with pytest.raises(account_store.CredentialDecryptionError):
                account_store.load_credentials(user)
        assert 'synthetic' in account_store.load_credentials(user)


def run_callback(refresh_token, stored_error=None):
    """Mock Google exchange and session writes without network or real accounts."""
    credentials = SimpleNamespace(refresh_token=refresh_token, id_token='synthetic-id-token', client_id='client', to_json=lambda: '{"refresh_token":"synthetic"}')
    flow = SimpleNamespace(code_verifier=None, fetch_token=lambda **kwargs: None, credentials=credentials)
    request = SimpleNamespace(session={'oauth_state': 'state'}, url='http://127.0.0.1:8000/auth/callback?code=fake&state=state')
    with (patch.object(web_auth.oauth_state_store, 'consume', return_value={'nonce':'nonce', 'verifier':'verifier'}),
          patch.object(web_auth, '_configuration', return_value=('client.json', 'http://127.0.0.1:8000/auth/callback')),
          patch.object(web_auth, '_flow', return_value=flow),
          patch.object(web_auth, '_verified_claims', return_value={'sub':'verified-sub'}),
          patch.object(web_auth, 'get_or_create_user', return_value='verified-user'),
          patch.object(web_auth, 'load_credentials', **({'side_effect': stored_error} if stored_error is not None else {'return_value': None})),
          patch.object(web_auth, 'store_credentials') as save,
          patch.object(web_auth.session_store, 'revoke'),
          patch.object(web_auth.session_store, 'issue', return_value=('sid','csrf'))):
        try:
            response = web_auth.callback(request, code='fake', state='state')
            return response.status_code, save.call_count
        except HTTPException as exc:
            return exc.status_code, save.call_count


def test_verified_reauth_recovers_unreadable_token_only_with_new_refresh_token():
    assert run_callback('fresh-refresh', account_store.CredentialDecryptionError('invalid')) == (303, 1)
    assert run_callback(None, account_store.CredentialDecryptionError('invalid')) == (409, 0)


def test_invalid_encryption_configuration_does_not_replace_credentials():
    assert run_callback('fresh-refresh', account_store.CredentialStoreError('missing key')) == (503, 0)


def test_missing_refresh_token_never_creates_broken_connection():
    assert run_callback(None) == (409, 0)


def test_tenant_gmail_diagnostics_are_safe_and_actionable():
    with patch.object(tenant, 'load_credentials', side_effect=account_store.CredentialDecryptionError('details')):
        with pytest.raises(HTTPException) as exc:
            tenant.user_gmail_service('verified-user')
    assert exc.value.status_code == 503
    assert 'decrypt' in exc.value.detail
    assert 'details' not in exc.value.detail
