"""Account-scoped, read-only JSON data export.

Never queries Gmail, exports OAuth credentials, or reads global/unowned tables.
The caller obtains user_id from an authenticated server-side session.
"""

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from api.account_store import DEFAULT_PATH as ACCOUNTS_PATH
from api.draft_ledger import DEFAULT_PATH as LEDGER_PATH
from api.jobs import DEFAULT_PATH as JOBS_PATH
from api.local_drafts import _decode as decode_working_reply, LocalDraftError
from api.account_store import CredentialStoreError
from api.session_store import DEFAULT_DB as SESSIONS_PATH
from api.usage import _DB_DEFAULT as USAGE_PATH

MAX_ROWS_PER_TABLE = 10000
MAX_EXPORT_BYTES = 8 * 1024 * 1024


class ExportTooLarge(Exception):
    """The export exceeds a configured safety limit; no partial export is sent."""


class ExportUnavailable(Exception):
    """The source cannot be safely read or decrypted."""


@contextmanager
def _read_only_db(env_name: str, default: Path):
    """Read an existing SQLite file without creating or migrating it."""
    path = Path(os.getenv(env_name, str(default)))
    if path.is_symlink():
        raise ExportUnavailable("Unsafe export data store")
    if not path.is_file():
        yield None
        return
    try:
        connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA busy_timeout=10000")
        try:
            yield connection
        finally:
            connection.close()
    except (sqlite3.Error, OSError) as exc:
        raise ExportUnavailable("Cannot read account export data") from exc


def _has_table(connection, table: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None


def _owned(connection, table: str, columns: tuple[str, ...], user_id: str):
    """Whitelisted table/columns only; bounded SELECT scoped to exact owner."""
    if connection is None or not _has_table(connection, table):
        return []
    # Names are hardcoded by the server, not user-supplied SQL identifiers.
    projection = ", ".join(columns)
    owner = 'user_id' if table in {
        'draft_approvals', 'draft_message_approvals', 'local_reply_previews',
        'browser_sessions'
    } else 'owner_id'
    rows = connection.execute(
        f"SELECT {projection} FROM {table} WHERE {owner}=? ORDER BY rowid LIMIT ?",
        (user_id, MAX_ROWS_PER_TABLE + 1),
    ).fetchall()
    if len(rows) > MAX_ROWS_PER_TABLE:
        raise ExportTooLarge("Account export exceeds the record limit")
    return [dict(row) for row in rows]


def _account(connection, user_id: str):
    if connection is None or not _has_table(connection, 'users'):
        return None
    row = connection.execute(
        'SELECT id, google_sub FROM users WHERE id=?', (user_id,)
    ).fetchone()
    return dict(row) if row else None


def build_account_export(user_id: str) -> bytes:
    """Produce complete JSON bytes or fail before returning any account data."""
    if not isinstance(user_id, str) or not user_id.strip():
        raise ExportUnavailable("Missing authenticated account")

    try:
        with _read_only_db('YESTERBOX_ACCOUNTS_DB', ACCOUNTS_PATH) as con:
            account = _account(con, user_id)
        if account is None:
            raise ExportUnavailable("Account record not found")

        with _read_only_db('YESTERBOX_JOBS_DB', JOBS_PATH) as con:
            jobs = _owned(con, 'jobs', (
                'id', 'kind', 'status', 'created_at', 'updated_at',
                'attempts', 'next_run_at', 'error_code', 'result_json',
            ), user_id)
            for job in jobs:
                raw = job.pop('result_json')
                job['result'] = json.loads(raw) if raw is not None else None
            cached = _owned(con, 'assessment_cache', ('payload', 'created_utc'), user_id)
            cached_assessments = [
                {'created_utc': row['created_utc'], 'assessment': json.loads(row['payload'])}
                for row in cached
            ]

        with _read_only_db('YESTERBOX_DRAFT_LEDGER_DB', LEDGER_PATH) as con:
            approvals = _owned(con, 'draft_message_approvals', (
                'thread_id', 'message_id', 'status', 'draft_id',
                'approved_at', 'updated_at',
            ), user_id)
            legacy_approvals = _owned(con, 'draft_approvals', (
                'thread_id', 'message_id', 'status', 'draft_id',
                'approved_at', 'updated_at',
            ), user_id)
            drafts = _owned(con, 'local_reply_previews', (
                'message_id', 'encrypted_payload', 'revision',
                'synced_revision', 'updated_at',
            ), user_id)
            working_replies = [
                decode_working_reply(
                    row['encrypted_payload'], row['message_id'],
                    row['revision'], row['synced_revision'], row['updated_at'],
                )
                for row in drafts
            ]

        with _read_only_db('YESTERBOX_SESSIONS_DB', SESSIONS_PATH) as con:
            sessions = _owned(con, 'browser_sessions', (
                'created_at', 'last_seen', 'expires_at',
            ), user_id)

        with _read_only_db('YESTERBOX_USAGE_DB', USAGE_PATH) as con:
            usage = _owned(con, 'openai_usage', (
                'id', 'operation', 'job_id', 'model', 'recorded_at',
                'prompt_tokens', 'completion_tokens', 'estimated_usd',
            ), user_id)
            reservations = _owned(con, 'ai_budget_reservations', (
                'created_at', 'reserved_usd', 'state',
            ), user_id)

        payload = {
            'format': 'yesterbox-account-export',
            'schema_version': 1,
            'exported_at': datetime.now(timezone.utc).isoformat(),
            'account': account,
            'assessment_jobs': jobs,
            'cached_assessments': cached_assessments,
            'gmail_draft_approvals': approvals,
            'legacy_gmail_draft_approvals': legacy_approvals,
            'working_replies': working_replies,
            'browser_session_activity': sessions,
            'ai_usage': usage,
            'ai_budget_reservations': reservations,
            'exclusions': [
                'OAuth tokens, encrypted credentials, browser session secrets and CSRF hashes',
                'Gmail messages and drafts stored at Google (not stored by Yesterbox)',
                'Unowned legacy assessments, global security events and worker heartbeats',
            ],
        }
        data = (json.dumps(payload, ensure_ascii=False, separators=(',', ':'), allow_nan=False) + '\n').encode('utf-8')
        if len(data) > MAX_EXPORT_BYTES:
            raise ExportTooLarge("Account export exceeds the byte limit")
        return data
    except (ExportTooLarge, ExportUnavailable):
        raise
    except (sqlite3.Error, ValueError, TypeError, KeyError, UnicodeError, LocalDraftError, CredentialStoreError) as exc:
        # No content, secret, or SQL details are returned to HTTP clients.
        raise ExportUnavailable("Account export unavailable") from exc
