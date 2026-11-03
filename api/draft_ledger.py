"""Account-scoped SQLite ledger for draft approvals. Stores metadata only.

A single unique (user_id, thread_id) record prevents a second API process or
server restart from repeating a Gmail create request. An uncertain result blocks
further creation until manually reconciled. No email body or OAuth token stored.
"""
import os
import sqlite3
import time
import uuid
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent.parent / '.yesterbox_cache' / 'draft_ledger.sqlite3'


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
    db.execute('''CREATE TABLE IF NOT EXISTS draft_approvals (
        user_id TEXT NOT NULL,
        thread_id TEXT NOT NULL,
        message_id TEXT NOT NULL,
        operation_id TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('pending', 'saved', 'uncertain')),
        draft_id TEXT,
        approved_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL,
        PRIMARY KEY (user_id, thread_id)
    )''')
    db.commit()
    return db


def reserve(user_id: str, thread_id: str, message_id: str) -> str | None:
    """Atomically reserve a user+thread; None means an approval already exists."""
    operation = uuid.uuid4().hex
    now = int(time.time())
    with _connection() as db:
        try:
            db.execute('''INSERT INTO draft_approvals
                (user_id, thread_id, message_id, operation_id, status, approved_at, updated_at)
                VALUES (?, ?, ?, ?, 'pending', ?, ?)''',
                (user_id, thread_id, message_id, operation, now, now))
        except sqlite3.IntegrityError:
            return None
    return operation


def mark_saved(user_id: str, thread_id: str, operation_id: str, draft_id: str):
    with _connection() as db:
        cursor = db.execute('''UPDATE draft_approvals SET status='saved', draft_id=?, updated_at=?
            WHERE user_id=? AND thread_id=? AND operation_id=? AND status='pending' ''',
            (draft_id, int(time.time()), user_id, thread_id, operation_id))
        if cursor.rowcount != 1:
            raise RuntimeError('Draft reservation missing; verify Gmail before retrying')


def mark_uncertain(user_id: str, thread_id: str, operation_id: str):
    with _connection() as db:
        db.execute('''UPDATE draft_approvals SET status='uncertain', updated_at=?
            WHERE user_id=? AND thread_id=? AND operation_id=? AND status='pending' ''',
            (int(time.time()), user_id, thread_id, operation_id))


def get(user_id: str, thread_id: str):
    with _connection() as db:
        row = db.execute('''SELECT thread_id,message_id,status,draft_id,approved_at,updated_at
            FROM draft_approvals WHERE user_id=? AND thread_id=?''', (user_id, thread_id)).fetchone()
    if not row:
        return None
    return dict(zip(('thread_id','message_id','status','draft_id','approved_at','updated_at'), row))


def recent(user_id: str, limit: int = 25):
    with _connection() as db:
        rows = db.execute('''SELECT thread_id,message_id,status,draft_id,approved_at,updated_at
            FROM draft_approvals WHERE user_id=? ORDER BY approved_at DESC LIMIT ?''', (user_id, min(max(limit, 1), 50))).fetchall()
    keys = ('thread_id','message_id','status','draft_id','approved_at','updated_at')
    return [dict(zip(keys, row)) for row in rows]
