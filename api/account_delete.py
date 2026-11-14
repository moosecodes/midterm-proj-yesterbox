"""Guarded, account-scoped deletion of Yesterbox-owned records.

Never calls Gmail's delete API or modifies mailbox messages/drafts. Feature
is intentionally disabled by default until the operator has verified its
backup-retention and restore protocol. Legacy/unowned tables are excluded.

Multi-database cleanup is not atomic. The account is marked 'deleting' first;
any error leaves it disabled for operator reconciliation and retry.
"""
from __future__ import annotations

from api import account_store, draft_ledger, jobs, session_store, usage
from api.google_disconnect import _revoke_google_token
from tools.deletion_registry import record_deleted_id, contains_deleted_id
from tools.offsite_deletion_registry import publish_deleted_id, reconcile_local_registry
from tools.deletion_approval import make_request, verify_approval, require_pinned_signer, ApprovalError
import secrets
import time
import os


class AccountCleanupFailed(RuntimeError):
    """Account disabled, but deletion did not complete; operator action required."""


def _remove_owned(con, table: str, column: str, user_id: str) -> int:
    """Only internal fixed table/column names, never client-supplied SQL."""
    assert (table, column) in {
        ('jobs', 'owner_id'),
        ('assessment_cache', 'owner_id'),
        ('draft_approvals', 'user_id'),
        ('draft_message_approvals', 'user_id'),
        ('local_reply_previews', 'user_id'),
        ('browser_sessions', 'user_id'),
        ('openai_usage', 'owner_id'),
        ('ai_budget_reservations', 'owner_id'),
    }
    if not con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone():
        return 0
    cursor = con.execute(f'DELETE FROM {table} WHERE {column}=?', (user_id,))
    if con.execute(f'SELECT 1 FROM {table} WHERE {column}=? LIMIT 1',
                   (user_id,)).fetchone():
        raise AccountCleanupFailed('Account data removal verification failed')
    return cursor.rowcount


def _sweep_owned(user_id: str, *, receipt_sha256: str) -> dict[str, int]:
    """One-time gated cleanup. Locks account DB to fence scoped writes."""
    if os.getenv('YESTERBOX_ENABLE_ACCOUNT_DELETION') != '1':
        raise AccountCleanupFailed('Account deletion is not enabled')
    # Privileged reconciliation must independently verify remote history too;
    # do not let a direct retry bypass the off-site durability requirement.
    reconcile_local_registry()
    # Never permanently erase rows without a separately durable restoration fence.
    if not contains_deleted_id(user_id):
        raise AccountCleanupFailed('Independent deletion registry is missing the account')
    if not isinstance(receipt_sha256, str) or len(receipt_sha256) != 64:
        raise AccountCleanupFailed('Signed operator approval required')
    counts: dict[str, int] = {}
    with account_store._db() as account_con:
        account_con.execute('BEGIN IMMEDIATE')
        state = account_con.execute('SELECT deletion_state FROM users WHERE id=?',
                                    (user_id,)).fetchone()
        if state is None or state[0] != 'deleting':
            raise AccountCleanupFailed('Account must be disabled before cleanup')
        gate = account_con.execute(
            'SELECT state,receipt_sha256 FROM pending_account_deletions WHERE user_id=?',
            (user_id,)).fetchone()
        if gate != ('finalizing', receipt_sha256):
            raise AccountCleanupFailed('Signed operator approval is not active')
        # Account writes have a lock ordering of accounts -> owned database.
        # Delete both legacy and newer ledger records to prevent re-import.
        stores = (
            (jobs._db, (('jobs', 'owner_id'), ('assessment_cache', 'owner_id'))),
            (draft_ledger._connection, (
                ('draft_approvals', 'user_id'),
                ('draft_message_approvals', 'user_id'),
                ('local_reply_previews', 'user_id'),
            )),
            (session_store._db, (('browser_sessions', 'user_id'),)),
            (usage._db, (
                ('openai_usage', 'owner_id'),
                ('ai_budget_reservations', 'owner_id'),
            )),
        )
        for connect, tables in stores:
            with connect() as con:
                con.execute('BEGIN IMMEDIATE')
                for table, column in tables:
                    counts[table] = _remove_owned(con, table, column, user_id)
        # Account row and its encrypted credentials will be removed only
        # after all other account-owned databases have been cleared.
        account_con.execute(
            'INSERT OR IGNORE INTO deleted_account_ids (user_id,deleted_at) '
            'VALUES (?,CAST(strftime(\'%s\',\'now\') AS INTEGER))', (user_id,)
        )
        account_con.execute("DELETE FROM users WHERE id=? AND deletion_state='deleting'", (user_id,))
        # A completed deletion cannot replay its old request or receipt.
        account_con.execute('DELETE FROM pending_account_deletions WHERE user_id=?', (user_id,))
    return counts


def pending_request(user_id: str) -> dict:
    # Export only from the trusted live accounts DB, never arbitrary user input.
    with account_store._db() as con:
        row = con.execute("""SELECT p.nonce,p.requested_at,p.state
            FROM pending_account_deletions p JOIN users u ON p.user_id=u.id
            WHERE p.user_id=? AND u.deletion_state='deleting'""",
            (user_id,)).fetchone()
    if row is None or row[2] != 'pending':
        raise AccountCleanupFailed('No pending deletion awaiting approval')
    return make_request(user_id=user_id, nonce=row[0], requested_at=row[1])


def delete_account(user_id: str) -> dict:
    # Suspend access & publish a marker; do NOT destroy data until Mac approval.
    if not isinstance(user_id, str) or not user_id:
        raise AccountCleanupFailed('Invalid owner')
    # Misconfiguration must reject up front, not strand a new request forever.
    try:
        require_pinned_signer()
    except ApprovalError as exc:
        raise AccountCleanupFailed('Offline approval authority is not configured') from exc
    try:
        if not account_store.mark_account_deleting(user_id):
            raise AccountCleanupFailed('Account is absent or deletion already started')
    except account_store.GmailWriteFenceUnavailable as exc:
        raise AccountCleanupFailed('Unable to safely begin account deletion') from exc
    try:
        with account_store._db() as con:
            con.execute('BEGIN IMMEDIATE')
            con.execute("""INSERT INTO pending_account_deletions
                (user_id,nonce,requested_at,state) VALUES (?,?,?,'pending')""",
                (user_id, secrets.token_hex(32), int(time.time())))
        reconcile_local_registry()
        record_deleted_id(user_id)
        publish_deleted_id(user_id)
        # Pending accounts cannot use sessions or jobs. Their credentials and
        # associated records remain intact until operator verification.
        session_store.revoke_user(user_id)
        jobs.cancel_owned_jobs(user_id)
    except Exception as exc:
        raise AccountCleanupFailed('Account disabled; operator reconciliation required') from exc
    return {'deleted': False, 'pending_operator_approval': True,
            'gmail_messages_or_drafts_deleted': False}


def finalize_account(approval: dict) -> dict:
    # Operator-only: no HTTP route. Signing key stays on trusted Mac.
    if os.getenv('YESTERBOX_ENABLE_ACCOUNT_DELETION') != '1':
        raise AccountCleanupFailed('Account deletion is not enabled')
    if not isinstance(approval, dict) or not isinstance(approval.get('payload'), dict):
        raise AccountCleanupFailed('Signed operator approval required')
    user_id = approval['payload'].get('user_id')
    try:
        request = pending_request(user_id)
        # Validate the entire versioned history before any permanent cleanup.
        receipt_sha256 = verify_approval(approval, request=request)
        reconcile_local_registry()
        if not contains_deleted_id(user_id):
            raise AccountCleanupFailed('Independent deletion registry is missing account')
        # One-time state transition, serialized by the accounts DB.
        with account_store._db() as con:
            con.execute('BEGIN IMMEDIATE')
            row = con.execute("""SELECT state FROM pending_account_deletions
                WHERE user_id=? AND nonce=?""", (user_id, request['nonce'])).fetchone()
            if row is None or row[0] != 'pending':
                raise AccountCleanupFailed('Approval already consumed or pending request replaced')
            result = con.execute("""UPDATE pending_account_deletions
                SET state='finalizing',receipt_sha256=? WHERE user_id=? AND nonce=?
                AND state='pending'""", (receipt_sha256, user_id, request['nonce']))
            if result.rowcount != 1:
                raise AccountCleanupFailed('Approval is no longer pending')
        # Only AFTER independent authorization do we revoke & erase credentials.
        credentials_json, connected = account_store.take_credentials_for_disconnect(user_id)
        if not connected:
            revocation = 'not_applicable'
        elif credentials_json and _revoke_google_token(credentials_json):
            revocation = 'confirmed'
        else:
            revocation = 'unverified'
        counts = _sweep_owned(user_id, receipt_sha256=receipt_sha256)
        return {'deleted': True, 'google_revocation': revocation,
                'deleted_record_counts': counts,
                'gmail_messages_or_drafts_deleted': False,
                'unowned_legacy_data_excluded': True}
    except (ApprovalError, AccountCleanupFailed) as exc:
        raise AccountCleanupFailed('Operator approval unavailable or invalid') from exc
    except Exception as exc:
        raise AccountCleanupFailed('Account disabled; operator reconciliation required') from exc
