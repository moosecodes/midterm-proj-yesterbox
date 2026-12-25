"""Encrypted, account-scoped working reply previews.

These are NOT Gmail drafts and never trigger Gmail writes. One working copy per
account and source message; generation replaces it, edits use revision checks.
Bodies are encrypted at rest and expire 30 days after the last modification.
"""
import json
import os
import sqlite3
import time
from pathlib import Path

from cryptography.fernet import InvalidToken
from api.account_store import _cipher
from api.draft_ledger import DEFAULT_PATH as LEDGER_PATH

TTL_SECONDS = 30 * 24 * 60 * 60


class LocalDraftError(Exception):
    pass


class RevisionConflict(LocalDraftError):
    pass


def _database():
    # Reuse the existing backed-up draft-ledger SQLite file, but never put
    # plaintext email bodies or draft bodies in the approval history table.
    path = Path(os.getenv('YESTERBOX_DRAFT_LEDGER_DB', str(LEDGER_PATH)))
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise LocalDraftError('Invalid working-draft storage location')
    old_umask = os.umask(0o077)
    try:
        con = sqlite3.connect(path, timeout=20)
    finally:
        os.umask(old_umask)
    con.execute('PRAGMA busy_timeout=20000')
    con.execute('''CREATE TABLE IF NOT EXISTS local_reply_previews (
        user_id TEXT NOT NULL, message_id TEXT NOT NULL,
        encrypted_payload BLOB NOT NULL, revision INTEGER NOT NULL,
        synced_revision INTEGER, updated_at INTEGER NOT NULL,
        PRIMARY KEY (user_id, message_id)
    )''')
    con.execute('CREATE INDEX IF NOT EXISTS idx_local_previews_expiry ON local_reply_previews(updated_at)')
    con.execute('DELETE FROM local_reply_previews WHERE updated_at<?',
                (int(time.time()) - TTL_SECONDS,))
    con.commit()
    return con


def _encode(to, subject, body, stale, hold=None):
    payload = json.dumps({
        'to': to, 'subject': subject, 'body': body,
        'stale_conversation': bool(stale),
        # Suggested or added calendar hold (api.calendar_holds), or None.
        'hold': hold,
    }, ensure_ascii=False)
    return _cipher().encrypt(payload.encode('utf-8'))


def _decode(encrypted, message_id, revision, synced_revision, updated_at):
    try:
        obj = json.loads(_cipher().decrypt(encrypted))
    except (InvalidToken, UnicodeDecodeError, ValueError, TypeError) as exc:
        raise LocalDraftError('Unable to read encrypted working draft') from exc
    return {
        'message_id': message_id, 'to': obj['to'],
        'subject': obj['subject'], 'body': obj['body'],
        'stale_conversation': obj['stale_conversation'],
        'hold': obj.get('hold'),
        'revision': revision,
        'synced': synced_revision == revision,
        'updated_at': updated_at,
    }


def load(user_id, message_id):
    with _database() as con:
        row = con.execute('''SELECT encrypted_payload, revision, synced_revision,
            updated_at FROM local_reply_previews
            WHERE user_id=? AND message_id=?''', (user_id, message_id)).fetchone()
        if row and row[3] < int(time.time()) - TTL_SECONDS:
            con.execute('DELETE FROM local_reply_previews WHERE user_id=? AND message_id=?',
                        (user_id, message_id))
            return None
    return _decode(row[0], message_id, row[1], row[2], row[3]) if row else None


def replace_generated(user_id, message_id, to, subject, body, stale=False, hold=None):
    """Replace the entire working copy only after AI generation succeeds."""
    encrypted = _encode(to, subject, body, stale, hold)
    now = int(time.time())
    with _database() as con:
        con.execute('BEGIN IMMEDIATE')
        con.execute('''INSERT INTO local_reply_previews
            (user_id, message_id, encrypted_payload, revision, synced_revision, updated_at)
            VALUES (?, ?, ?, 1, NULL, ?)
            ON CONFLICT(user_id,message_id) DO UPDATE SET
                encrypted_payload=excluded.encrypted_payload,
                revision=local_reply_previews.revision+1,
                synced_revision=NULL, updated_at=excluded.updated_at''',
            (user_id, message_id, encrypted, now))
        row = con.execute('''SELECT revision FROM local_reply_previews
            WHERE user_id=? AND message_id=?''', (user_id, message_id)).fetchone()
    return row[0]


def update_body(user_id, message_id, body, expected_revision):
    """Prevent late editor requests from overwriting regenerated replies."""
    with _database() as con:
        con.execute('BEGIN IMMEDIATE')
        row = con.execute('''SELECT encrypted_payload, revision, synced_revision, updated_at
            FROM local_reply_previews WHERE user_id=? AND message_id=?''',
            (user_id, message_id)).fetchone()
        if row is None or row[1] != expected_revision:
            raise RevisionConflict('Working draft changed; reload before editing')
        if row[3] < int(time.time()) - TTL_SECONDS:
            raise RevisionConflict('Working draft expired; generate again')
        obj = _decode(row[0], message_id, row[1], row[2], row[3])
        encrypted = _encode(obj['to'], obj['subject'], body, obj['stale_conversation'], obj['hold'])
        new_revision = expected_revision + 1
        con.execute('''UPDATE local_reply_previews SET encrypted_payload=?, revision=?,
            synced_revision=NULL, updated_at=?
            WHERE user_id=? AND message_id=? AND revision=?''',
            (encrypted, new_revision, int(time.time()), user_id, message_id, expected_revision))
    return new_revision


def set_hold(user_id, message_id, hold):
    """Record a calendar hold. The reply text and its revision do not change."""
    with _database() as con:
        con.execute('BEGIN IMMEDIATE')
        row = con.execute('''SELECT encrypted_payload, revision, synced_revision, updated_at
            FROM local_reply_previews WHERE user_id=? AND message_id=?''',
            (user_id, message_id)).fetchone()
        if row is None:
            raise LocalDraftError('Working draft no longer exists')
        obj = _decode(row[0], message_id, *row[1:])
        con.execute('''UPDATE local_reply_previews SET encrypted_payload=?
            WHERE user_id=? AND message_id=?''',
            (_encode(obj['to'], obj['subject'], obj['body'], obj['stale_conversation'], hold),
             user_id, message_id))


def mark_synced(user_id, message_id, revision):
    """Best-effort post-Gmail-write metadata; never part of the Gmail transaction."""
    with _database() as con:
        con.execute('''UPDATE local_reply_previews SET synced_revision=revision
            WHERE user_id=? AND message_id=? AND revision=?''',
            (user_id, message_id, revision))
