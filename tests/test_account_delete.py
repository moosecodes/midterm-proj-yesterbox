"""Offline safety regression tests for gated account deletion.

No Gmail APIs, network calls, or production databases are touched.
"""
import sqlite3
import io
import hashlib
from tools import offline_deletion_checkpoint as checkpoint
from tools import deletion_approval as approval

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from api import (
    account_delete, account_store, draft_ledger, local_drafts,
    session_store, usage,
)
from api.jobs import create_job, claim_next, finish_job, get_owned_job
from api.tenant import install_tenant_api
from tools.deletion_registry import deleted_ids, _connect_for_write
from tools import offsite_deletion_registry as offsite


@pytest.fixture
def env(tmp_path, monkeypatch):
    for name, file in {
        'YESTERBOX_ACCOUNTS_DB': 'accounts.sqlite3',
        'YESTERBOX_JOBS_DB': 'jobs.sqlite3',
        'YESTERBOX_DRAFT_LEDGER_DB': 'draft_ledger.sqlite3',
        'YESTERBOX_SESSIONS_DB': 'sessions.sqlite3',
        'YESTERBOX_USAGE_DB': 'usage.sqlite3',
    }.items():
        monkeypatch.setenv(name, str(tmp_path / file))
    monkeypatch.setenv('YESTERBOX_TOKEN_ENCRYPTION_KEY', Fernet.generate_key().decode())
    monkeypatch.setenv('YESTERBOX_DELETION_REGISTRY_DB', str(tmp_path / 'separate-registry' / 'registry.sqlite3'))
    monkeypatch.setenv(offsite.BUCKET_ENV, 'isolated-test-registry')
    monkeypatch.setenv(offsite.ENDPOINT_ENV, 'https://nyc3.digitaloceanspaces.com')

    # Production requires an existing independent registry before deletion.
    # Use a private, empty test registry; never contact production storage.
    with _connect_for_write():
        pass

    class FakeRemote:
        def __init__(self):
            self.objects = {}
        def put_object(self, *, Bucket, Key, Body, **kw):
            if Key in self.objects:
                raise AssertionError('Append-only objects must never overwrite')
            self.objects[Key] = Body
        def get_bucket_versioning(self, *, Bucket):
            return {'Status': 'Enabled'}
        def get_object(self, *, Bucket, Key, VersionId=None):
            if VersionId not in (None, 'v1'):
                raise ValueError('Unexpected version')
            return {'Body': io.BytesIO(self.objects[Key])}
        def list_object_versions(self, *, Bucket, Prefix, **kw):
            return {'Versions': [{'Key': k, 'VersionId': 'v1'}
                                 for k in self.objects if k.startswith(Prefix)],
                    'DeleteMarkers': [], 'IsTruncated': False}

    remote = FakeRemote()
    monkeypatch.setattr(offsite, '_client', lambda: remote)
    signer = tmp_path / 'trusted-operator'
    signer.mkdir(mode=0o700)
    checkpoint.generate_keys(signer, password='correct horse battery staple')
    public = signer / 'checkpoint-public.pem'
    monkeypatch.setenv(approval.PUBLIC_KEY_ENV, str(public))
    monkeypatch.setenv(approval.PUBLIC_SHA_ENV, hashlib.sha256(public.read_bytes()).hexdigest())
    checkpoint.add_checkpoint(signer, password='correct horse battery staple', initialize=True,
        remote=(('isolated-test-registry','https://nyc3.digitaloceanspaces.com',offsite.PREFIX), set()))
    alice = account_store.get_or_create_user('alice-example-sub')
    bob = account_store.get_or_create_user('bob-example-sub')
    account_store.store_credentials(alice, '{"refresh_token":"ALICE_TEST_ONLY"}')
    account_store.store_credentials(bob, '{"refresh_token":"BOB_TEST_ONLY"}')

    ja = create_job(owner_id=alice)['id']
    jb = create_job(owner_id=bob)['id']
    claimed_id, token, owner = claim_next(with_token=True, owner_mode='tenant')
    assert (claimed_id, owner) == (ja, alice)

    local_drafts.replace_generated(alice, 'a-msg', 'a@example.invalid', 'subject', 'ALICE DRAFT')
    local_drafts.replace_generated(bob, 'b-msg', 'b@example.invalid', 'subject', 'BOB DRAFT')
    operation_a = draft_ledger.reserve(alice, 'a-thread', 'a-msg')
    operation_b = draft_ledger.reserve(bob, 'b-thread', 'b-msg')
    assert operation_a and operation_b
    draft_ledger.mark_saved(alice, 'a-thread', operation_a, 'gmail-a')
    draft_ledger.mark_saved(bob, 'b-thread', operation_b, 'gmail-b')
    with usage._db() as db:
        for uid in [alice, bob]:
            db.execute('''INSERT INTO openai_usage
                (id,owner_id,operation,job_id,model,recorded_at,prompt_tokens,completion_tokens)
                VALUES (?,?,?,?,?,?,?,?)''', (uid, uid, 'assessment', ja, 'test-model', '2026-01-01', 1, 1))
        db.execute('''CREATE TABLE ai_budget_reservations (
            id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, created_at TEXT NOT NULL,
            reserved_usd TEXT NOT NULL, state TEXT NOT NULL)''')
        for uid in [alice, bob]:
            db.execute('INSERT INTO ai_budget_reservations VALUES (?,?,?,?,?)',
                       (uid, uid, '2026-01-01', '0.01', 'reserved'))

    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key='test-secret-' * 5)
    install_tenant_api(app)

    @app.post('/test-login/{who}')
    def login(who: str, request: Request):
        uid = {'alice': alice, 'bob': bob}[who]
        sid, csrf = session_store.issue(uid)
        request.session['sid'] = sid
        request.session['csrf'] = csrf
        return {'csrf': csrf}

    with TestClient(app) as client:
        yield client, alice, bob, ja, jb, token, tmp_path


def _login(client, who='alice'):
    return client.post('/test-login/' + who).json()['csrf']


def _delete(client, csrf, confirmation='DELETE MY ACCOUNT'):
    return client.post('/api/v2/account/delete',
                       json={'confirm': confirmation}, headers={'X-CSRF-Token': csrf})


def _signed_receipt(env, user_id, *, now=None):
    # Synthetic offline operator: sign only after a real in-memory Spaces marker.
    _, _, _, _, _, _, tmp = env
    signer = tmp / 'trusted-operator'
    uid_set = offsite.remote_deleted_ids()
    scope = ('isolated-test-registry','https://nyc3.digitaloceanspaces.com',offsite.PREFIX)
    remote = scope, {hashlib.sha256(uid.encode()).hexdigest() for uid in uid_set}
    checkpoint.add_checkpoint(signer, password='correct horse battery staple', remote=remote)
    return approval.issue_approval(signer, account_delete.pending_request(user_id),
        password='correct horse battery staple', remote=remote, now=now)


def test_disabled_by_default_and_requires_auth_csrf_and_typed_confirmation(env, monkeypatch):
    client, alice, *_ = env
    assert client.post('/api/v2/account/delete',
                       json={'confirm': 'DELETE MY ACCOUNT'}).status_code == 401
    csrf = _login(client)
    monkeypatch.setenv('YESTERBOX_ENABLE_ACCOUNT_DELETION', '1')
    assert client.post('/api/v2/account/delete',
                       json={'confirm': 'DELETE MY ACCOUNT'}).status_code == 403
    assert _delete(client, csrf, 'delete').status_code == 422
    assert client.post('/api/v2/account/delete',
        json={'confirm': 'DELETE MY ACCOUNT'},
        headers={'X-CSRF-Token': csrf, 'Origin': 'https://attacker.example'}).status_code == 403
    monkeypatch.delenv('YESTERBOX_ENABLE_ACCOUNT_DELETION')
    assert _delete(client, csrf).status_code == 503
    assert account_store.account_is_usable(alice)
    assert account_store.load_credentials(alice) is not None


def test_deletion_cleans_owned_databases_fences_workers_keeps_other_account(env, monkeypatch):
    client, alice, bob, ja, jb, token, directory = env
    monkeypatch.setenv('YESTERBOX_ENABLE_ACCOUNT_DELETION', '1')
    revoked = []
    monkeypatch.setattr(account_delete, '_revoke_google_token',
                        lambda data: revoked.append(data) or True)
    csrf = _login(client)
    other_sid, _ = session_store.issue(alice)
    response = _delete(client, csrf)
    assert response.status_code == 202, response.text
    assert response.json()['pending_operator_approval'] is True
    assert response.json()['deleted'] is False
    assert account_store.load_credentials(alice) is not None
    assert get_owned_job(ja, alice) is not None
    # A separately signed operator receipt is required for destructive cleanup.
    with pytest.raises(account_delete.AccountCleanupFailed):
        account_delete._sweep_owned(alice, receipt_sha256='0' * 64)
    data = account_delete.finalize_account(_signed_receipt(env, alice))
    assert data['deleted'] is True
    assert data['google_revocation'] == 'confirmed'
    assert data['gmail_messages_or_drafts_deleted'] is False
    assert data['deleted_record_counts']['jobs'] == 1
    assert data['deleted_record_counts']['local_reply_previews'] == 1
    assert len(revoked) == 1 and 'ALICE_TEST_ONLY' in revoked[0]
    assert 'ALICE_TEST_ONLY' not in response.text

    assert client.get('/api/v2/jobs').status_code == 401
    assert session_store.resolve(other_sid) is None
    assert account_store.load_credentials(alice) is None
    assert get_owned_job(ja, alice) is None
    assert local_drafts.load(alice, 'a-msg') is None
    assert draft_ledger.approvals_in_thread(alice, 'a-thread') == []
    with usage._db() as db:
        for table in ['openai_usage', 'ai_budget_reservations']:
            assert db.execute(f'SELECT COUNT(*) FROM {table} WHERE owner_id=?',
                              (alice,)).fetchone()[0] == 0
            assert db.execute(f'SELECT COUNT(*) FROM {table} WHERE owner_id=?',
                              (bob,)).fetchone()[0] == 1
    assert alice in deleted_ids()
    assert bob not in deleted_ids()
    assert not account_store.account_is_usable(alice)
    assert account_store.account_is_usable(bob)
    assert get_owned_job(jb, bob) is not None
    assert local_drafts.load(bob, 'b-msg')['body'] == 'BOB DRAFT'
    assert draft_ledger.approvals_in_thread(bob, 'b-thread')[0]['draft_id'] == 'gmail-b'
    assert account_store.load_credentials(bob) is not None
    # Old workers cannot recreate deleted results or sessions.
    with pytest.raises(ValueError, match='lease was lost'):
        finish_job(ja, result={'personal': 'data'}, claim_token=token)
    with pytest.raises(account_store.AccountDeletionInProgress):
        create_job(owner_id=alice)
    with pytest.raises(account_store.AccountDeletionInProgress):
        local_drafts.replace_generated(alice, 'z', 'to', 'subject', 'BAD')
    with pytest.raises(account_store.AccountDeletionInProgress):
        draft_ledger.reserve(alice, 't', 'm')
    with pytest.raises(account_store.AccountDeletionInProgress, match='Account unavailable'):
        session_store.issue(alice)
    # Fresh consent creates a NEW account, not a resurrected old account.
    replacement = account_store.get_or_create_user('alice-example-sub')
    assert replacement != alice
    assert account_store.account_is_usable(replacement)


def test_failed_provider_revocation_is_reported_without_resurrecting_data(env, monkeypatch):
    client, alice, *_ = env
    monkeypatch.setenv('YESTERBOX_ENABLE_ACCOUNT_DELETION', '1')
    monkeypatch.setattr(account_delete, '_revoke_google_token', lambda _: False)
    csrf = _login(client)
    response = _delete(client, csrf)
    assert response.status_code == 202
    assert account_delete.finalize_account(_signed_receipt(env, alice))['google_revocation'] == 'unverified'
    assert not account_store.account_is_usable(alice)


def test_partial_failure_disables_account_and_allows_privileged_reconciliation(env, monkeypatch):
    client, alice, bob, *_ = env
    monkeypatch.setenv('YESTERBOX_ENABLE_ACCOUNT_DELETION', '1')
    monkeypatch.setattr(account_delete, '_revoke_google_token', lambda _: True)
    old_remove = account_delete._remove_owned

    def fail_usage(db, table, owner_col, user_id):
        if table == 'openai_usage' and user_id == alice:
            raise sqlite3.OperationalError('synthetic cleanup failure')
        return old_remove(db, table, owner_col, user_id)

    monkeypatch.setattr(account_delete, '_remove_owned', fail_usage)
    csrf = _login(client)
    response = _delete(client, csrf)
    assert response.status_code == 202
    signed = _signed_receipt(env, alice)
    with pytest.raises(account_delete.AccountCleanupFailed):
        account_delete.finalize_account(signed)
    assert not account_store.account_is_usable(alice)
    assert client.get('/api/v2/jobs').status_code == 401
    assert account_store.load_credentials(bob) is not None
    with account_store._db() as db:
        assert db.execute('SELECT deletion_state FROM users WHERE id=?',
                          (alice,)).fetchone()[0] == 'deleting'
    monkeypatch.setattr(account_delete, '_remove_owned', old_remove)
    # A consumed approval cannot be automatically replayed after partial
    # cleanup. The account remains disabled pending privileged reconciliation.
    with pytest.raises(account_delete.AccountCleanupFailed):
        account_delete.finalize_account(signed)
    with account_store._db() as db:
        assert db.execute('SELECT deletion_state FROM users WHERE id=?',
                          (alice,)).fetchone()[0] == 'deleting'


def test_inflight_ai_usage_cannot_recreate_deleted_rows(env, monkeypatch):
    from types import SimpleNamespace
    client, alice, *_ = env
    monkeypatch.setenv('YESTERBOX_ENABLE_ACCOUNT_DELETION', '1')
    monkeypatch.setattr(account_delete, '_revoke_google_token', lambda _: True)
    csrf = _login(client)
    assert _delete(client, csrf).status_code == 202
    account_delete.finalize_account(_signed_receipt(env, alice))
    completion = SimpleNamespace(
        model='gpt-4o-mini',
        usage=SimpleNamespace(prompt_tokens=12, completion_tokens=5),
    )
    with usage.usage_scope(alice, operation='draft_preview'):
        assert usage.record_response(completion) is False
    with usage._db() as db:
        assert db.execute('SELECT COUNT(*) FROM openai_usage WHERE owner_id=?',
                          (alice,)).fetchone()[0] == 0


def test_mark_deleting_blocks_login_and_new_local_writes_before_cleanup(env):
    _, alice, bob, *_ = env
    sid, _ = session_store.issue(alice)
    assert account_store.mark_account_deleting(alice)
    assert session_store.resolve(sid) is None
    with pytest.raises(account_store.AccountDeletionInProgress):
        account_store.get_or_create_user('alice-example-sub')
    with pytest.raises(account_store.AccountDeletionInProgress):
        create_job(owner_id=alice)
    with pytest.raises(account_store.AccountDeletionInProgress):
        local_drafts.replace_generated(alice, 'm', 'to', 'subject', 'body')
    assert account_store.account_is_usable(bob)
    # This is an intentionally incomplete deletion state, not a final delete.
    with account_store._db() as db:
        assert db.execute('SELECT deletion_state FROM users WHERE id=?',
                          (alice,)).fetchone()[0] == 'deleting'


def test_unavailable_independent_registry_fails_closed(env, monkeypatch):
    client, alice, *_ = env
    monkeypatch.setenv('YESTERBOX_ENABLE_ACCOUNT_DELETION', '1')
    monkeypatch.delenv('YESTERBOX_DELETION_REGISTRY_DB')
    csrf = _login(client)
    response = _delete(client, csrf)
    assert response.status_code == 503
    assert not account_store.account_is_usable(alice)
    with account_store._db() as con:
        assert con.execute('SELECT deletion_state FROM users WHERE id=?', (alice,)).fetchone()[0] == 'deleting'


def test_offsite_outage_disables_account_but_does_not_erase_user_data(env, monkeypatch):
    client, alice, bob, *_ = env
    monkeypatch.setenv('YESTERBOX_ENABLE_ACCOUNT_DELETION', '1')
    def offline():
        raise OSError('synthetic remote outage')
    monkeypatch.setattr(offsite, '_client', offline)
    csrf = _login(client)
    result = _delete(client, csrf)
    assert result.status_code == 503
    assert 'synthetic' not in result.text
    with account_store._db() as db:
        assert db.execute('SELECT deletion_state FROM users WHERE id=?',
                          (alice,)).fetchone()[0] == 'deleting'
    # Records remain for operator recovery: no irreversible sweep ran.
    with usage._db() as db:
        assert db.execute('SELECT COUNT(*) FROM openai_usage WHERE owner_id=?',
                          (alice,)).fetchone()[0] == 1
    assert account_store.load_credentials(bob) is not None


def test_offsite_confirmation_occurs_before_owned_row_cleanup(env, monkeypatch):
    client, alice, *_ = env
    monkeypatch.setenv('YESTERBOX_ENABLE_ACCOUNT_DELETION', '1')
    def unconfirmed(*a, **kw):
        raise offsite.OffsiteRegistryError('synthetic remote readback mismatch')
    monkeypatch.setattr(account_delete, 'publish_deleted_id', unconfirmed)
    csrf = _login(client)
    assert _delete(client, csrf).status_code == 503
    with usage._db() as db:
        assert db.execute('SELECT COUNT(*) FROM openai_usage WHERE owner_id=?',
                          (alice,)).fetchone()[0] == 1
    assert not account_store.account_is_usable(alice)


def test_missing_signed_approval_never_deletes_data(env, monkeypatch):
    client, alice, *_ = env
    monkeypatch.setenv('YESTERBOX_ENABLE_ACCOUNT_DELETION', '1')
    assert _delete(client, _login(client)).status_code == 202
    with pytest.raises(account_delete.AccountCleanupFailed):
        account_delete.finalize_account({})
    assert account_store.load_credentials(alice) is not None
    with usage._db() as db:
        assert db.execute('SELECT COUNT(*) FROM openai_usage WHERE owner_id=?', (alice,)).fetchone()[0] == 1


def test_expired_or_wrong_nonce_receipt_is_refused(env, monkeypatch):
    import time
    client, alice, *_ = env
    monkeypatch.setenv('YESTERBOX_ENABLE_ACCOUNT_DELETION', '1')
    assert _delete(client, _login(client)).status_code == 202
    receipt = _signed_receipt(env, alice)
    corrupted = __import__('copy').deepcopy(receipt)
    corrupted['payload']['nonce'] = 'f' * 64
    with pytest.raises(account_delete.AccountCleanupFailed):
        account_delete.finalize_account(corrupted)
    with monkeypatch.context() as patches:
        patches.setattr(approval.time, 'time', lambda: receipt['payload']['expires_at'] + 1)
        with pytest.raises(account_delete.AccountCleanupFailed):
            account_delete.finalize_account(receipt)
    assert account_store.load_credentials(alice) is not None


def test_signed_approval_cannot_be_replayed_after_success(env, monkeypatch):
    client, alice, *_ = env
    monkeypatch.setenv('YESTERBOX_ENABLE_ACCOUNT_DELETION', '1')
    monkeypatch.setattr(account_delete, '_revoke_google_token', lambda _: True)
    assert _delete(client, _login(client)).status_code == 202
    receipt = _signed_receipt(env, alice)
    assert account_delete.finalize_account(receipt)['deleted'] is True
    with pytest.raises(account_delete.AccountCleanupFailed):
        account_delete.finalize_account(receipt)


def test_remote_history_rollback_blocks_signed_approval(env, monkeypatch):
    client, alice, *_ = env
    monkeypatch.setenv('YESTERBOX_ENABLE_ACCOUNT_DELETION', '1')
    assert _delete(client, _login(client)).status_code == 202
    receipt = _signed_receipt(env, alice)
    remote = offsite._client()
    remote.objects.clear()  # Simulate total erasure, including versions.
    with pytest.raises(account_delete.AccountCleanupFailed):
        account_delete.finalize_account(receipt)
    assert account_store.load_credentials(alice) is not None


def test_signer_key_fingerprint_mismatch_blocks_cleanup(env, monkeypatch):
    client, alice, *_ = env
    monkeypatch.setenv('YESTERBOX_ENABLE_ACCOUNT_DELETION', '1')
    assert _delete(client, _login(client)).status_code == 202
    receipt = _signed_receipt(env, alice)
    monkeypatch.setenv(approval.PUBLIC_SHA_ENV, '0' * 64)
    with pytest.raises(account_delete.AccountCleanupFailed):
        account_delete.finalize_account(receipt)
    assert account_store.load_credentials(alice) is not None


def test_stale_checkpoint_fails_if_another_pending_deletion_is_published(env, monkeypatch):
    client, alice, bob, *_ = env
    monkeypatch.setenv('YESTERBOX_ENABLE_ACCOUNT_DELETION', '1')
    assert _delete(client, _login(client)).status_code == 202
    alice_receipt = _signed_receipt(env, alice)
    # The remote history evolves after Alice's approval is signed.
    assert _delete(client, _login(client, who='bob')).status_code == 202
    with pytest.raises(account_delete.AccountCleanupFailed):
        account_delete.finalize_account(alice_receipt)
    assert account_store.load_credentials(alice) is not None
    assert account_store.load_credentials(bob) is not None


def test_signature_corruption_never_authorizes_cleanup(env, monkeypatch):
    import copy
    client, alice, *_ = env
    monkeypatch.setenv('YESTERBOX_ENABLE_ACCOUNT_DELETION', '1')
    assert _delete(client, _login(client)).status_code == 202
    receipt = _signed_receipt(env, alice)
    forged = copy.deepcopy(receipt)
    forged['signature'] = 'AAA='
    with pytest.raises(account_delete.AccountCleanupFailed):
        account_delete.finalize_account(forged)
    assert account_store.load_credentials(alice) is not None


def test_pending_request_persists_and_has_unique_nonce(env, monkeypatch):
    client, alice, bob, *_ = env
    monkeypatch.setenv('YESTERBOX_ENABLE_ACCOUNT_DELETION', '1')
    assert _delete(client, _login(client)).status_code == 202
    first = account_delete.pending_request(alice)
    assert len(first['nonce']) == 64
    assert account_delete.pending_request(alice) == first
    assert _delete(client, _login(client, who='bob')).status_code == 202
    second = account_delete.pending_request(bob)
    assert first['nonce'] != second['nonce']


def test_unconfigured_signer_rejects_before_disabling_account(env, monkeypatch):
    client, alice, *_ = env
    monkeypatch.setenv('YESTERBOX_ENABLE_ACCOUNT_DELETION', '1')
    monkeypatch.delenv(approval.PUBLIC_KEY_ENV)
    assert _delete(client, _login(client)).status_code == 503
    assert account_store.account_is_usable(alice)
    assert account_store.load_credentials(alice) is not None


def test_operator_finalization_respects_deletion_feature_flag(env, monkeypatch):
    client, alice, *_ = env
    monkeypatch.setenv('YESTERBOX_ENABLE_ACCOUNT_DELETION', '1')
    assert _delete(client, _login(client)).status_code == 202
    receipt = _signed_receipt(env, alice)
    monkeypatch.setenv('YESTERBOX_ENABLE_ACCOUNT_DELETION', '0')
    with pytest.raises(account_delete.AccountCleanupFailed, match='not enabled'):
        account_delete.finalize_account(receipt)
    assert account_store.load_credentials(alice) is not None


def test_operator_cli_signs_receipt_from_private_request_file(env, monkeypatch):
    import getpass
    client, alice, _, _, _, _, tmp = env
    monkeypatch.setenv('YESTERBOX_ENABLE_ACCOUNT_DELETION', '1')
    assert _delete(client, _login(client)).status_code == 202
    signer = tmp / 'trusted-operator'
    scope = ('isolated-test-registry', 'https://nyc3.digitaloceanspaces.com', offsite.PREFIX)
    remote = (scope, {hashlib.sha256(x.encode()).hexdigest() for x in offsite.remote_deleted_ids()})
    checkpoint.add_checkpoint(signer, password='correct horse battery staple', remote=remote)
    request_file = tmp / 'pending-request.json'
    receipt_file = tmp / 'signed-receipt.json'
    assert approval.main(['request', '--user-id', alice, '--output', str(request_file)]) == 0
    monkeypatch.setattr(getpass, 'getpass', lambda prompt: 'correct horse battery staple')
    assert approval.main(['approve', '--directory', str(signer),
                          '--request', str(request_file), '--output', str(receipt_file)]) == 0
    assert receipt_file.stat().st_mode & 0o077 == 0
    result = account_delete.finalize_account(__import__('json').loads(receipt_file.read_text()))
    assert result['deleted'] is True


def test_operator_cli_end_to_end_and_old_backup_restore_rejected(env, monkeypatch):
    """Disposable staging rehearsal, using synthetic accounts and fake Spaces.

    Exercise the actual CLI export/sign/finalize entrypoints, then prove a
    pre-deletion SQLite snapshot cannot be staged after a deletion was signed.
    No network, Gmail, or production data is involved.
    """
    import getpass
    import json
    import os
    from tools import backup_sqlite as backups

    client, alice, bob, _, _, _, tmp = env
    monkeypatch.setenv('YESTERBOX_ENABLE_ACCOUNT_DELETION', '1')
    monkeypatch.setattr(account_delete, '_revoke_google_token', lambda _: True)

    # Represent a verified backup produced before the account owner deleted.
    snapshot = backups.create_backup(
        tmp / 'synthetic-pre-deletion-snapshots', env=os.environ,
        require_all=False,
    )

    result = _delete(client, _login(client))
    assert result.status_code == 202
    assert result.json()['pending_operator_approval'] is True
    assert result.json()['deleted'] is False
    assert not account_store.account_is_usable(alice)
    assert account_store.load_credentials(alice) is not None
    assert account_store.load_credentials(bob) is not None

    request = tmp / 'pending-request.json'
    receipt = tmp / 'approved-receipt.json'
    signer = tmp / 'trusted-operator'
    assert approval.main(['request', '--user-id', alice, '--output', str(request)]) == 0
    assert request.stat().st_mode & 0o077 == 0

    # Simulate the separately administered Mac checkpointing the exact Spaces
    # history after the deletion marker has been published.
    identifiers = offsite.remote_deleted_ids()
    scope = ('isolated-test-registry', 'https://nyc3.digitaloceanspaces.com', offsite.PREFIX)
    remote = (scope, {hashlib.sha256(uid.encode()).hexdigest() for uid in identifiers})
    checkpoint.add_checkpoint(
        signer, password='correct horse battery staple', remote=remote,
    )
    assert checkpoint.verify_remote(signer, remote=remote) == 1

    monkeypatch.setattr(getpass, 'getpass', lambda _: 'correct horse battery staple')
    assert approval.main([
        'approve', '--directory', str(signer),
        '--request', str(request), '--output', str(receipt),
    ]) == 0
    assert receipt.stat().st_mode & 0o077 == 0
    assert approval.main(['finalize', '--receipt', str(receipt)]) == 0
    assert account_store.load_credentials(alice) is None
    assert account_store.load_credentials(bob) is not None

    # The signed receipt is single-use and deleted credentials cannot return.
    assert approval.main(['finalize', '--receipt', str(receipt)]) == 1
    assert not account_store.account_is_usable(alice)

    # A historic database backup still contains the deleted account.  Even
    # with a complete remote registry, restoring that snapshot must fail.
    monkeypatch.setenv('YESTERBOX_ENV', 'production')
    stage = tmp / 'forbidden-restored-databases'
    with pytest.raises(ValueError, match='restore|resurrect|tombstone'):
        backups.stage_restore(
            snapshot, stage,
            deletion_registry=tmp / 'separate-registry' / 'registry.sqlite3',
            offline_checkpoint_dir=signer,
        )
    assert not stage.exists()
