"""Short-lived, single-use OAuth state registry for Google web login.

Only a SHA-256 state digest is persisted, never the OAuth verifier or token.
"""
import hashlib
import os
import sqlite3
import time
from pathlib import Path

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
        expires_at INTEGER NOT NULL
    )''')
    con.commit()
    return con


def _digest(state: str):
    return hashlib.sha256(state.encode('utf-8')).hexdigest()


def register(state: str, *, now=None):
    if not isinstance(state, str) or len(state) < 20:
        raise ValueError('Invalid OAuth state')
    ts = int(time.time() if now is None else now)
    with _db() as con:
        con.execute('DELETE FROM pending_oauth_states WHERE expires_at <= ?', (ts,))
        con.execute('INSERT INTO pending_oauth_states VALUES (?, ?)',
                    (_digest(state), ts + STATE_TTL_SECONDS))


def consume(state: str | None, *, now=None) -> bool:
    """Atomically consume only a live state. Replays return False."""
    if not isinstance(state, str) or len(state) < 20:
        return False
    ts = int(time.time() if now is None else now)
    with _db() as con:
        row = con.execute(
            'DELETE FROM pending_oauth_states WHERE state_digest=? AND expires_at>? RETURNING state_digest',
            (_digest(state), ts),
        ).fetchone()
        con.execute('DELETE FROM pending_oauth_states WHERE expires_at <= ?', (ts,))
        return row is not None


def discard(state: str | None):
    if not isinstance(state, str) or not state:
        return
    with _db() as con:
        con.execute('DELETE FROM pending_oauth_states WHERE state_digest=?', (_digest(state),))
