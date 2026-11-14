"""Encrypted per-user Google credential store.

This module does not authenticate a browser request. Callers MUST obtain user_id
from a server-verified session, never from client-provided identity headers.
"""

import os
import sqlite3
from pathlib import Path
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken

DEFAULT_PATH = Path(__file__).resolve().parent.parent / '.yesterbox_cache' / 'accounts.sqlite3'


class CredentialStoreError(Exception):
    """Credential storage or decryption failed; do not expose secrets in logs."""


class CredentialDecryptionError(CredentialStoreError):
    """Stored ciphertext cannot be decrypted with the configured key."""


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
        row = con.execute('SELECT id FROM users WHERE google_sub=?',
                          (verified_google_sub,)).fetchone()
        return row[0]


def store_credentials(user_id: str, credentials_json: str) -> None:
    """Encrypt serialized OAuth credentials for an existing user."""
    if not isinstance(credentials_json, str) or not credentials_json:
        raise ValueError('Credentials must be nonempty JSON text')
    encrypted = _cipher().encrypt(credentials_json.encode('utf-8'))
    with _db() as con:
        con.execute('BEGIN IMMEDIATE')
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


def has_credentials(user_id: str) -> bool:
    """Whether this account currently has a stored Google connection."""
    with _db() as con:
        return con.execute('SELECT 1 FROM google_credentials WHERE user_id=?',
                           (user_id,)).fetchone() is not None
