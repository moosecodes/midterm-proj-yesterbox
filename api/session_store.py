"""Opaque, revocable, database-backed browser sessions. No tokens returned in API JSON."""
import hashlib
import os
import secrets
import sqlite3
import time
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parent.parent / '.yesterbox_cache' / 'sessions.sqlite3'
IDLE_SECONDS = 30 * 60
ABSOLUTE_SECONDS = 12 * 60 * 60


def _db():
    path = Path(os.environ.get('YESTERBOX_SESSIONS_DB', str(DEFAULT_DB)))
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise RuntimeError('Refusing symlink sessions database')
    old = os.umask(0o077)
    try:
        con = sqlite3.connect(path, timeout=20)
    finally:
        os.umask(old)
    con.execute('PRAGMA busy_timeout=20000')
    con.execute('''CREATE TABLE IF NOT EXISTS browser_sessions (
        token_hash TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        csrf_hash TEXT NOT NULL,
        created_at INTEGER NOT NULL,
        last_seen INTEGER NOT NULL,
        expires_at INTEGER NOT NULL
    )''')
    con.commit()
    return con


def _hash(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def issue(user_id: str, *, now=None):
    """Create an opaque session handle and separate CSRF secret."""
    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError('Invalid user identity')
    from api.account_store import account_write_scope
    ts = int(time.time() if now is None else now)
    token, csrf = secrets.token_urlsafe(48), secrets.token_urlsafe(32)
    with account_write_scope(user_id):
        with _db() as con:
            con.execute('INSERT INTO browser_sessions VALUES (?,?,?,?,?,?)',
                        (_hash(token), user_id, _hash(csrf), ts, ts, ts + ABSOLUTE_SECONDS))
    return token, csrf


def resolve(token: str | None, *, now=None, refresh=True):
    if not token or not isinstance(token, str):
        return None
    ts = int(time.time() if now is None else now)
    with _db() as con:
        row = con.execute('SELECT user_id,csrf_hash,last_seen,expires_at FROM browser_sessions WHERE token_hash=?',
                          (_hash(token),)).fetchone()
        if not row:
            return None
        user_id, csrf_hash, last_seen, expires = row
        from api.account_store import account_is_usable
        if not account_is_usable(user_id):
            con.execute('DELETE FROM browser_sessions WHERE token_hash=?', (_hash(token),))
            return None
        if ts >= expires or ts - last_seen >= IDLE_SECONDS or ts < last_seen:
            con.execute('DELETE FROM browser_sessions WHERE token_hash=?', (_hash(token),))
            return None
        if refresh:
            con.execute('UPDATE browser_sessions SET last_seen=? WHERE token_hash=?', (ts, _hash(token)))
        return {'user_id': user_id, 'csrf_hash': csrf_hash}


def check_csrf(token, csrf, *, now=None):
    record = resolve(token, now=now, refresh=False)
    if not record or not isinstance(csrf, str) or not csrf:
        return False
    return secrets.compare_digest(record['csrf_hash'], _hash(csrf))


def revoke(token):
    if token:
        with _db() as con:
            con.execute('DELETE FROM browser_sessions WHERE token_hash=?', (_hash(token),))


def revoke_user(user_id):
    with _db() as con:
        con.execute('DELETE FROM browser_sessions WHERE user_id=?', (user_id,))
