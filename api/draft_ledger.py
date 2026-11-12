"""Account-owned Gmail draft approval ledger, keyed by incoming message.

Preserves historical thread-keyed rows and migrates them non-destructively.
Pending/uncertain operations block every new write in their conversation
until the owner re-checks Gmail (see resolve_blocked).
Never stores message bodies or credentials.
"""
import os
import sqlite3
import time
import uuid
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent.parent / '.yesterbox_cache' / 'draft_ledger.sqlite3'
# A 'pending' row this old belongs to a request that died mid-write.
STALE_PENDING_SECONDS = 10 * 60
_KEYS = ('thread_id', 'message_id', 'status', 'draft_id', 'approved_at', 'updated_at')


def _connection():
    path = Path(os.getenv('YESTERBOX_DRAFT_LEDGER_DB', str(DEFAULT_PATH)))
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise RuntimeError('Refusing symlink draft ledger')
    old = os.umask(0o077)
    try:
        db = sqlite3.connect(path, timeout=20)
    finally:
        os.umask(old)
    db.execute('PRAGMA busy_timeout=20000')
    # Keep the old table for audit/rollback. Never replace or delete it.
    db.execute('''CREATE TABLE IF NOT EXISTS draft_approvals (
        user_id TEXT NOT NULL, thread_id TEXT NOT NULL, message_id TEXT NOT NULL,
        operation_id TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('pending','saved','uncertain')),
        draft_id TEXT, approved_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
        PRIMARY KEY (user_id, thread_id))''')
    db.execute('''CREATE TABLE IF NOT EXISTS draft_message_approvals (
        user_id TEXT NOT NULL, thread_id TEXT NOT NULL, message_id TEXT NOT NULL,
        operation_id TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('pending','saved','uncertain')),
        draft_id TEXT, approved_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
        PRIMARY KEY (user_id, thread_id, message_id))''')
    db.execute('''CREATE INDEX IF NOT EXISTS idx_draft_message_thread
        ON draft_message_approvals(user_id, thread_id)''')
    # Import legacy approvals on every open to safely handle rollbacks or older
    # writers. INSERT OR IGNORE never rewrites new-format status transitions.
    db.execute('''INSERT OR IGNORE INTO draft_message_approvals
        (user_id,thread_id,message_id,operation_id,status,draft_id,approved_at,updated_at)
        SELECT user_id,thread_id,message_id,operation_id,status,draft_id,approved_at,updated_at
        FROM draft_approvals''')
    db.commit()
    return db


def approvals_in_thread(user_id: str, thread_id: str):
    with _connection() as db:
        rows = db.execute('''SELECT thread_id,message_id,status,draft_id,approved_at,updated_at
            FROM draft_message_approvals WHERE user_id=? AND thread_id=?
            ORDER BY approved_at DESC, rowid DESC''', (user_id, thread_id)).fetchall()
    return [dict(zip(_KEYS, row)) for row in rows]


def reserve(user_id: str, thread_id: str, message_id: str) -> str | None:
    from api.account_store import account_write_scope
    with account_write_scope(user_id):
        return _reserve_locked(user_id, thread_id, message_id)


def _reserve_locked(user_id: str, thread_id: str, message_id: str) -> str | None:
    """Atomically lock one message; other pending/uncertain saves block the thread.

    The caller MUST verify that a new message follows prior saved replies and
    that no Gmail draft already exists in the conversation.
    """
    operation = uuid.uuid4().hex
    now = int(time.time())
    with _connection() as db:
        db.execute('BEGIN IMMEDIATE')
        rows = db.execute('''SELECT message_id,status FROM draft_message_approvals
            WHERE user_id=? AND thread_id=?''', (user_id, thread_id)).fetchall()
        if any(mid == message_id or status != 'saved' for mid, status in rows):
            return None
        db.execute('''INSERT INTO draft_message_approvals
            (user_id,thread_id,message_id,operation_id,status,approved_at,updated_at)
            VALUES (?,?,?,?,'pending',?,?)''',
            (user_id, thread_id, message_id, operation, now, now))
    return operation


def reserve_update(user_id: str, thread_id: str, message_id: str,
                   draft_id: str) -> str | None:
    from api.account_store import account_write_scope
    with account_write_scope(user_id):
        return _reserve_update_locked(user_id, thread_id, message_id, draft_id)


def _reserve_update_locked(user_id: str, thread_id: str, message_id: str,
                           draft_id: str) -> str | None:
    # Atomically reserve editing a previously saved, known Gmail draft.
    operation = uuid.uuid4().hex
    with _connection() as db:
        db.execute('BEGIN IMMEDIATE')
        rows = db.execute('''SELECT message_id,status,draft_id FROM draft_message_approvals
            WHERE user_id=? AND thread_id=?''', (user_id, thread_id)).fetchall()
        if rows != [(message_id, 'saved', draft_id)]:
            return None
        cur = db.execute('''UPDATE draft_message_approvals
            SET status='pending',operation_id=?,updated_at=?
            WHERE user_id=? AND thread_id=? AND message_id=?
              AND status='saved' AND draft_id=?''',
            (operation, int(time.time()), user_id, thread_id, message_id, draft_id))
        if cur.rowcount != 1:
            return None
    return operation


def mark_saved(user_id: str, thread_id: str, operation_id: str, draft_id: str):
    with _connection() as db:
        cursor = db.execute('''UPDATE draft_message_approvals SET status='saved',draft_id=?,updated_at=?
            WHERE user_id=? AND thread_id=? AND operation_id=? AND status='pending' ''',
            (draft_id, int(time.time()), user_id, thread_id, operation_id))
        if cursor.rowcount != 1:
            raise RuntimeError('Draft reservation missing; verify Gmail before retrying')


def mark_uncertain(user_id: str, thread_id: str, operation_id: str):
    with _connection() as db:
        db.execute('''UPDATE draft_message_approvals SET status='uncertain',updated_at=?
            WHERE user_id=? AND thread_id=? AND operation_id=? AND status='pending' ''',
            (int(time.time()), user_id, thread_id, operation_id))


def release(user_id: str, thread_id: str, operation_id: str) -> bool:
    """Drop a reservation after Gmail *definitely* refused the create.

    Only a still-pending row for this exact operation is removed, so a late
    call can never erase a saved or uncertain record.
    """
    with _connection() as db:
        cursor = db.execute('''DELETE FROM draft_message_approvals
            WHERE user_id=? AND thread_id=? AND operation_id=? AND status='pending' ''',
            (user_id, thread_id, operation_id))
    return cursor.rowcount == 1


def resolve_blocked(user_id: str, thread_id: str, draft_id: str | None, *, now=None) -> str | None:
    from api.account_store import account_write_scope
    with account_write_scope(user_id):
        return _resolve_blocked_locked(user_id, thread_id, draft_id, now)


def _resolve_blocked_locked(user_id, thread_id, draft_id, now):
    """Clear an uncertain (or long-abandoned pending) approval after a Gmail check.

    The caller MUST have just listed this conversation's Gmail drafts under
    the account write fence. draft_id is the single draft found there, or
    None when there is none. Returns 'adopted', 'released', or None when
    nothing is blocked or a write is still in flight.
    """
    ts = int(time.time() if now is None else now)
    with _connection() as db:
        db.execute('BEGIN IMMEDIATE')
        rows = db.execute('''SELECT message_id,status,updated_at FROM draft_message_approvals
            WHERE user_id=? AND thread_id=? AND status!='saved' ''', (user_id, thread_id)).fetchall()
        if not rows or any(status == 'pending' and updated_at > ts - STALE_PENDING_SECONDS
                           for _, status, updated_at in rows):
            return None
        for message_id, _, _ in rows:
            if draft_id:
                db.execute('''UPDATE draft_message_approvals SET status='saved',draft_id=?,updated_at=?
                    WHERE user_id=? AND thread_id=? AND message_id=? AND status!='saved' ''',
                    (draft_id, ts, user_id, thread_id, message_id))
            else:
                db.execute('''DELETE FROM draft_message_approvals
                    WHERE user_id=? AND thread_id=? AND message_id=? AND status!='saved' ''',
                    (user_id, thread_id, message_id))
    return 'adopted' if draft_id else 'released'


def get(user_id: str, thread_id: str):
    """Latest approval for compatibility with the existing reconciliation API."""
    approvals = approvals_in_thread(user_id, thread_id)
    return approvals[0] if approvals else None


def recent(user_id: str, limit: int = 25):
    with _connection() as db:
        rows = db.execute('''SELECT thread_id,message_id,status,draft_id,approved_at,updated_at
            FROM draft_message_approvals WHERE user_id=?
            ORDER BY approved_at DESC, rowid DESC LIMIT ?''',
            (user_id, min(max(limit, 1), 50))).fetchall()
    return [dict(zip(_KEYS, row)) for row in rows]
