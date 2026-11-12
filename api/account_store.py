"""Encrypted per-user Google credential store (not yet wired into HTTP routes).

This module does not authenticate a browser request. Callers MUST obtain user_id
from a server-verified session, never from client-provided identity headers.
"""

import os
import fcntl
import hashlib
import stat
from contextlib import contextmanager
import time
import sqlite3
from pathlib import Path
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken

DEFAULT_PATH = Path(__file__).resolve().parent.parent / '.yesterbox_cache' / 'accounts.sqlite3'
GMAIL_FENCE_WAIT_SECONDS = 15


class CredentialStoreError(Exception):
    """Credential storage or decryption failed; do not expose secrets in logs."""


class CredentialDecryptionError(CredentialStoreError):
    """Stored ciphertext cannot be decrypted with the configured key."""


class AccountDeletionInProgress(CredentialStoreError):
    """Account deletion has begun; account-owned writes are forbidden."""


class GmailWriteFenceUnavailable(CredentialStoreError):
    """Cannot establish the cross-process external-write/deletion barrier."""


def _gmail_fence_path(user_id: str) -> Path:
    """Use the shared accounts volume, not process-local /tmp or API memory."""
    if not isinstance(user_id, str) or not user_id:
        raise ValueError('Account owner required')
    accounts = Path(os.environ.get('YESTERBOX_ACCOUNTS_DB', str(DEFAULT_PATH)))
    directory = accounts.parent / '.gmail-write-fences'
    if directory.is_symlink():
        raise GmailWriteFenceUnavailable('Unsafe Gmail write-fence directory')
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        meta = directory.lstat()
        permissions = stat.S_IMODE(meta.st_mode)
        # Host Docker volumes may inherit setgid from a parent directory;
        # allow that bit only when group/other have no access whatsoever.
        if (not stat.S_ISDIR(meta.st_mode) or permissions & 0o077
                or (permissions & 0o700) != 0o700):
            raise GmailWriteFenceUnavailable('Gmail write-fence directory must be private')
    except OSError as exc:
        raise GmailWriteFenceUnavailable('Gmail write-fence directory unavailable') from exc
    return directory / (hashlib.sha256(user_id.encode('utf-8')).hexdigest() + '.lock')


@contextmanager
def gmail_write_fence(user_id: str):
    """Serialize Gmail draft writes with deletion across API processes/threads.

    Unlike an accounts SQLite write transaction, the per-account OS advisory
    lock may be held during a provider request. The deletion barrier obtains
    the same lock BEFORE committing deletion_state='deleting'. No remote write
    can outlive that committed barrier. The underlying accounts volume MUST be
    shared among API processes; multiple hosts need a distributed alternative.

    Lock files must never be unlinked: another waiter may hold their inode.
    A killed process releases its advisory lock automatically.
    """
    path = _gmail_fence_path(user_id)
    flags = os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0)
    flags |= getattr(os, 'O_CLOEXEC', 0)
    fd = None
    locked = False
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as exc:
        raise GmailWriteFenceUnavailable('Gmail write-fence unavailable') from exc
    try:
        try:
            info = os.fstat(fd)
        except OSError as exc:
            raise GmailWriteFenceUnavailable('Gmail write-fence unavailable') from exc
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise GmailWriteFenceUnavailable('Unsafe Gmail write-fence file')
        # Bound the wait: if Gmail hangs, deletion must fail closed, not proceed.
        deadline = time.monotonic() + GMAIL_FENCE_WAIT_SECONDS
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except BlockingIOError as exc:
                if time.monotonic() >= deadline:
                    raise GmailWriteFenceUnavailable('Gmail write-fence busy') from exc
                time.sleep(0.05)
            except OSError as exc:
                raise GmailWriteFenceUnavailable('Gmail write-fence unavailable') from exc
        # Recheck the account *after* acquiring the mutex. Initial session
        # authorization may predate another request's deletion barrier.
        with account_write_scope(user_id):
            pass
        yield
    finally:
        if locked:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)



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
    connection.execute('''CREATE TABLE IF NOT EXISTS pending_account_deletions (
        user_id TEXT PRIMARY KEY NOT NULL,
        nonce TEXT NOT NULL UNIQUE,
        requested_at INTEGER NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('pending','finalizing')),
        receipt_sha256 TEXT)''')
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
    # Deletion waits for an in-flight Gmail create/update to finish BEFORE
    # committing its access barrier. The lock is released immediately after
    # the transition; subsequent Gmail writes fail on the state recheck.
    try:
        with gmail_write_fence(user_id):
            with _db() as con:
                con.execute('BEGIN IMMEDIATE')
                cursor = con.execute("UPDATE users SET deletion_state='deleting' "
                                     "WHERE id=? AND deletion_state='active'", (user_id,))
                return cursor.rowcount == 1
    except AccountDeletionInProgress:
        return False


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
