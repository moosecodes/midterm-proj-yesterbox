"""Encrypted per-user Google credential store (not yet wired into HTTP routes).

This module does not authenticate a browser request. Callers MUST obtain user_id
from a server-verified session, never from client-provided identity headers.
"""

import os
from contextlib import contextmanager
import time
import sqlite3
from pathlib import Path
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken

DEFAULT_PATH = Path(__file__).resolve().parent.parent / '.yesterbox_cache' / 'accounts.sqlite3'


class CredentialStoreError(Exception):
    """Credential storage or decryption failed; do not expose secrets in logs."""


class CredentialDecryptionError(CredentialStoreError):
    """Stored ciphertext cannot be decrypted with the configured key."""


class AccountDeletionInProgress(CredentialStoreError):
    """Account deletion has begun; account-owned writes are forbidden."""


def _cipher():
    key = os.environ.get('YESTERBOX_TOKEN_ENCRYPTION_KEY')
    if not key:
        raise CredentialStoreError('Credential encryption is not configured')
    try:
        return Fernet(key.encode('ascii'))
    except (ValueError, TypeError, UnicodeError) as exc:
        raise CredentialStoreError('Invalid credential encryption configuration') from exc


def _db():
    path = Path(os.environ.get('YESTERBOX_ACCOUNTS_DB', str(DEFAULT_PATH)))
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.exists() and path.is_symlink():
        raise CredentialStoreError('Refusing symlink database')
    # A restrictive umask ensures new SQLite and journal files aren't world-readable.
    previous = os.umask(0o077)
    try:
        connection = sqlite3.connect(path, timeout=20)
    finally:
        os.umask(previous)
    connection.execute('PRAGMA foreign_keys=ON')
    connection.execute('PRAGMA busy_timeout=20000')
    connection.execute('''CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY, google_sub TEXT NOT NULL UNIQUE)''')
    user_columns = {r[1] for r in connection.execute('PRAGMA table_info(users)')}
    if 'deletion_state' not in user_columns:
        connection.execute("ALTER TABLE users ADD COLUMN deletion_state TEXT NOT NULL DEFAULT 'active'")
    connection.execute('''CREATE TABLE IF NOT EXISTS deleted_account_ids (
        user_id TEXT PRIMARY KEY, deleted_at INTEGER NOT NULL)''')
    connection.execute('''CREATE TABLE IF NOT EXISTS google_credentials (
        user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        encrypted_json BLOB NOT NULL)''')
    connection.commit()
    return connection


def get_or_create_user(verified_google_sub: str) -> str:
    """Use ONLY the 'sub' from a verified Google ID token.

    This function does not itself verify Google tokens.
    """
    if not isinstance(verified_google_sub, str) or not verified_google_sub.strip() or len(verified_google_sub) > 255:
        raise ValueError('Invalid verified subject')
    with _db() as con:
        con.execute('INSERT OR IGNORE INTO users (id, google_sub) VALUES (?, ?)',
                    (str(uuid4()), verified_google_sub))
        row = con.execute('SELECT id,deletion_state FROM users WHERE google_sub=?',
                          (verified_google_sub,)).fetchone()
        if row[1] != 'active':
            raise AccountDeletionInProgress('Account deletion in progress')
        return row[0]


def store_credentials(user_id: str, credentials_json: str) -> None:
    """Encrypt serialized OAuth credentials for an existing user."""
    if not isinstance(credentials_json, str) or not credentials_json:
        raise ValueError('Credentials must be nonempty JSON text')
    encrypted = _cipher().encrypt(credentials_json.encode('utf-8'))
    with account_write_scope(user_id) as con:
        cursor = con.execute('''UPDATE google_credentials SET encrypted_json=? WHERE user_id=?''',
                             (encrypted, user_id))
        if cursor.rowcount == 0:
            try:
                con.execute('INSERT INTO google_credentials (user_id, encrypted_json) VALUES (?, ?)',
                            (user_id, encrypted))
            except sqlite3.IntegrityError as exc:
                raise CredentialStoreError('Unknown account') from exc


def load_credentials(user_id: str) -> str | None:
    """Return credentials only for the authenticated user supplied by caller."""
    cipher = _cipher()
    with _db() as con:
        row = con.execute('SELECT encrypted_json FROM google_credentials WHERE user_id=?',
                          (user_id,)).fetchone()
    if row is None:
        return None
    try:
        return cipher.decrypt(row[0]).decode('utf-8')
    except (InvalidToken, UnicodeDecodeError) as exc:
        raise CredentialDecryptionError('Unable to decrypt stored credentials') from exc


def disconnect_google(user_id: str) -> None:
    """Delete local credentials; provider-side OAuth revocation is a separate step."""
    with _db() as con:
        con.execute('DELETE FROM google_credentials WHERE user_id=?', (user_id,))


def take_credentials_for_disconnect(user_id: str) -> tuple[str | None, bool]:
    """Atomically delete one user's credentials and return revocation material.

    Return (decrypted JSON or None, whether a credential row existed). Local
    disconnection must work even with an unreadable encryption key/ciphertext.
    Callers must not log the returned data.
    """
    with _db() as con:
        con.execute('BEGIN IMMEDIATE')
        row = con.execute(
            'SELECT encrypted_json FROM google_credentials WHERE user_id=?',
            (user_id,),
        ).fetchone()
        if row is None:
            return None, False
        con.execute('DELETE FROM google_credentials WHERE user_id=?', (user_id,))

    # Never undo the deletion if remote revocation cannot be attempted.
    try:
        return _cipher().decrypt(row[0]).decode('utf-8'), True
    except (CredentialStoreError, InvalidToken, UnicodeDecodeError):
        return None, True



def account_is_usable(user_id: str) -> bool:
    """Prevent deleted/deleting users from accessing any existing session.

    Legacy test-only session identities with no accounts row remain compatible.
    Never infer an identity from the request; callers must verify their session.
    """
    with _db() as con:
        tombstone = con.execute(
            'SELECT 1 FROM deleted_account_ids WHERE user_id=?', (user_id,)
        ).fetchone()
        if tombstone:
            return False
        row = con.execute('SELECT deletion_state FROM users WHERE id=?', (user_id,)).fetchone()
    return row is None or row[0] == 'active'


@contextmanager
def account_write_scope(user_id: str):
    """Serialize account-owned writes with deletion in the account DB.

    Lock ordering: accounts -> account-owned DB. No provider/network calls
    are allowed while holding this scope. Absent legacy test IDs are accepted,
    but deleted ID tombstones are permanently denied.
    """
    if not user_id:
        raise ValueError('Account owner required')
    with _db() as con:
        con.execute('BEGIN IMMEDIATE')
        if con.execute('SELECT 1 FROM deleted_account_ids WHERE user_id=?',
                       (user_id,)).fetchone():
            raise AccountDeletionInProgress('Account unavailable')
        row = con.execute('SELECT deletion_state FROM users WHERE id=?',
                          (user_id,)).fetchone()
        if row is not None and row[0] != 'active':
            raise AccountDeletionInProgress('Account unavailable')
        yield con


def mark_account_deleting(user_id: str) -> bool:
    """Commit an irreversible access barrier before attempting cleanup.

    The deletion_state remains 'deleting' if a later cleanup step fails,
    allowing safe operator-only retries without reactivating sessions.
    """
    with _db() as con:
        con.execute('BEGIN IMMEDIATE')
        cursor = con.execute("UPDATE users SET deletion_state='deleting' "
                             "WHERE id=? AND deletion_state='active'", (user_id,))
        return cursor.rowcount == 1


def finish_account_deletion(user_id: str) -> None:
    """Delete the account row and leave only a random-ID safety tombstone."""
    with _db() as con:
        con.execute('BEGIN IMMEDIATE')
        row = con.execute('SELECT deletion_state FROM users WHERE id=?',
                          (user_id,)).fetchone()
        if row is None or row[0] != 'deleting':
            raise AccountDeletionInProgress('Deletion is not prepared')
        con.execute('INSERT OR IGNORE INTO deleted_account_ids (user_id,deleted_at) VALUES (?,?)',
                    (user_id, int(time.time())))
        con.execute("DELETE FROM users WHERE id=? AND deletion_state='deleting'", (user_id,))
