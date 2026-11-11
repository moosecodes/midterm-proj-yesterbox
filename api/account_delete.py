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


class AccountCleanupFailed(RuntimeError):
    """Account disabled, but deletion did not complete; operator action required."""


def _remove_owned(con, table: str, column: str, user_id: str) -> int:
    """Only internal fixed table/column names, never client-supplied SQL."""
    assert (table, column) in {
        ('jobs', 'owner_id'),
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


def _sweep_owned(user_id: str) -> dict[str, int]:
    """Idempotent cleanup. Locks account DB to fence scoped writes until done."""
    # Privileged reconciliation must independently verify remote history too;
    # do not let a direct retry bypass the off-site durability requirement.
    reconcile_local_registry()
    # Never permanently erase rows without a separately durable restoration fence.
    if not contains_deleted_id(user_id):
        raise AccountCleanupFailed('Independent deletion registry is missing the account')
    counts: dict[str, int] = {}
    with account_store._db() as account_con:
        account_con.execute('BEGIN IMMEDIATE')
        state = account_con.execute('SELECT deletion_state FROM users WHERE id=?',
                                    (user_id,)).fetchone()
        if state is None or state[0] != 'deleting':
            raise AccountCleanupFailed('Account must be disabled before cleanup')
        # Account writes have a lock ordering of accounts -> owned database.
        # Delete both legacy and newer ledger records to prevent re-import.
        stores = (
            (jobs._db, (('jobs', 'owner_id'),)),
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
    return counts


def delete_account(user_id: str) -> dict:
    """Delete the verified session account; never take user IDs from JSON.

    A deletion failure leaves the user row in state 'deleting', barring new
    activity; a privileged operator can retry _sweep_owned after diagnosis.
    """
    if not isinstance(user_id, str) or not user_id:
        raise AccountCleanupFailed('Invalid owner')
    try:
        if not account_store.mark_account_deleting(user_id):
            raise AccountCleanupFailed('Account is absent or deletion already started')
    except account_store.GmailWriteFenceUnavailable as exc:
        # Do not start cleanup if an in-flight provider write cannot be fenced.
        # The account remains active; an operator may safely retry later.
        raise AccountCleanupFailed('Unable to safely begin account deletion') from exc
    # These operations must never trigger a Google write or create a draft.
    # Google credential removal happens first; remote revocation is best effort.
    credentials_json = None
    connected = False
    try:
        # Before any destructive cleanup, validate the complete remote history.
        # If remote records disappeared, refuse to proceed or recreate them
        # automatically. The account remains disabled for operator recovery.
        reconcile_local_registry()
        record_deleted_id(user_id)
        # A local SQLite commit is insufficient after total server loss.
        # A unique remote marker must be published AND read back first.
        publish_deleted_id(user_id)
        session_store.revoke_user(user_id)
        jobs.cancel_owned_jobs(user_id)
        credentials_json, connected = account_store.take_credentials_for_disconnect(user_id)
        # Revoke before sweeping: a later DB error must not silently skip
        # the only available opportunity to revoke the provider grant.
        if not connected:
            revocation = 'not_applicable'
        elif credentials_json and _revoke_google_token(credentials_json):
            revocation = 'confirmed'
        else:
            revocation = 'unverified'
        counts = _sweep_owned(user_id)
    except Exception as exc:
        # Deliberately do NOT reactivate the account or rollback partial
        # cross-database changes. No secrets or email text in exception.
        raise AccountCleanupFailed('Account disabled; operator reconciliation required') from exc

    return {
        'deleted': True,
        'google_revocation': revocation,
        'deleted_record_counts': counts,
        'gmail_messages_or_drafts_deleted': False,
        'unowned_legacy_data_excluded': True,
    }
