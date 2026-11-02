"""Short-lived, single-use encrypted PKCE and nonce storage for Google OAuth."""
import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

DEFAULT_DB = Path(__file__).resolve().parent.parent / '.yesterbox_cache' / 'oauth_states.sqlite3'
STATE_TTL_SECONDS = 600


def _db():
    path = Path(os.getenv('YESTERBOX_OAUTH_STATE_DB', str(DEFAULT_DB)))
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise RuntimeError('Refusing symlink OAuth state database')
    old = os.umask(0o077)
    try:
        con = sqlite3.connect(path, timeout=20)
    finally:
        os.umask(old)
    con.execute('PRAGMA busy_timeout=20000')
    con.execute('''CREATE TABLE IF NOT EXISTS pending_oauth_states (
        state_digest TEXT PRIMARY KEY,
        expires_at INTEGER NOT NULL,
        encrypted_context BLOB
    )''')
    # Non-destructive migration for Step 9C databases. Old rows have no context
    # and are intentionally not usable after the upgrade.
    cols = {r[1] for r in con.execute('PRAGMA table_info(pending_oauth_states)')}
    if 'encrypted_context' not in cols:
        con.execute('ALTER TABLE pending_oauth_states ADD COLUMN encrypted_context BLOB')
    con.commit()
    return con


def _cipher():
    key = os.getenv('YESTERBOX_TOKEN_ENCRYPTION_KEY')
    if not key:
        raise RuntimeError('OAuth transient encryption key is missing')
    try:
        return Fernet(key.encode())
    except (ValueError, TypeError) as exc:
        raise RuntimeError('Invalid OAuth transient encryption key') from exc


def _digest(state):
    return hashlib.sha256(state.encode('utf-8')).hexdigest()


def register(state: str, *, nonce: str, verifier: str, now=None):
    if not isinstance(state, str) or len(state) < 20:
        raise ValueError('Invalid OAuth state')
    if not isinstance(nonce, str) or len(nonce) < 20:
        raise ValueError('Invalid OAuth nonce')
    if not isinstance(verifier, str) or len(verifier) < 32:
        raise ValueError('Invalid PKCE verifier')
    ts = int(time.time() if now is None else now)
    encrypted = _cipher().encrypt(json.dumps({'nonce': nonce, 'verifier': verifier}).encode())
    with _db() as con:
        con.execute('DELETE FROM pending_oauth_states WHERE expires_at <= ?', (ts,))
        con.execute('INSERT INTO pending_oauth_states VALUES (?, ?, ?)',
                    (_digest(state), ts + STATE_TTL_SECONDS, encrypted))


def consume(state: str | None, *, now=None):
    """Atomically consume live state and return nonce/verifier, or None on failure."""
    if not isinstance(state, str) or len(state) < 20:
        return None
    ts = int(time.time() if now is None else now)
    with _db() as con:
        row = con.execute('''DELETE FROM pending_oauth_states
            WHERE state_digest=? AND expires_at>? RETURNING encrypted_context''',
            (_digest(state), ts)).fetchone()
        con.execute('DELETE FROM pending_oauth_states WHERE expires_at <= ?', (ts,))
    if not row or row[0] is None:
        return None
    try:
        data = json.loads(_cipher().decrypt(row[0]))
        if not isinstance(data.get('nonce'), str) or not isinstance(data.get('verifier'), str):
            return None
        return data
    except (InvalidToken, ValueError, TypeError, KeyError):
        return None


def discard(state: str | None):
    if not isinstance(state, str) or not state:
        return
    with _db() as con:
        con.execute('DELETE FROM pending_oauth_states WHERE state_digest=?', (_digest(state),))
