"""Independent, minimal registry of account IDs that must not be restored.

Keep this SQLite file on separately retained storage, outside Yesterbox's
live database volume and OUTSIDE the database backup/restore set. It records
random internal user IDs only, never Google subjects, email bodies or tokens.

A deletion must be recorded here *before* account-owned rows are erased.
If registry storage is unavailable, deletion fails closed with account access
already suspended. Keep this registry across disaster recovery.
"""
from __future__ import annotations

import os
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
import stat
import time

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / '.yesterbox_cache'
REGISTRY_ENV = 'YESTERBOX_DELETION_REGISTRY_DB'


def _path(value=None) -> Path:
    name = str(value) if value is not None else os.environ.get(REGISTRY_ENV)
    if not name:
        raise ValueError('Independent deletion registry is not configured')
    path = Path(name).expanduser().absolute()
    if path.resolve().is_relative_to(CACHE.resolve()):
        raise ValueError('Deletion registry must be outside live SQLite storage')
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError('Refusing symlink deletion registry')
    if path.exists() and not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError('Deletion registry must be a regular file')
    return path


def _connect_for_write(value=None):
    path = _path(value)
    if not path.parent.exists():
        path.parent.mkdir(parents=True, mode=0o700)
    if (path.parent.stat().st_mode & 0o077):
        raise ValueError('Deletion registry directory must be private (0700)')
    if path.exists():
        if path.stat().st_mode & 0o077:
            raise ValueError('Deletion registry file must be private (0600)')
    else:
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        if hasattr(os, 'O_NOFOLLOW'):
            flags |= os.O_NOFOLLOW
        try:
            fd = os.open(path, flags, 0o600)
            os.close(fd)
        except FileExistsError:
            # Another writer initialized it; revalidate before use.
            _path(path)
    db = sqlite3.connect(path, timeout=20)
    db.execute('PRAGMA busy_timeout=20000')
    db.execute('PRAGMA journal_mode=DELETE')
    db.execute('''CREATE TABLE IF NOT EXISTS deleted_users (
        user_id TEXT PRIMARY KEY NOT NULL,
        recorded_at INTEGER NOT NULL
    )''')
    db.commit()
    return db


@contextmanager
def _write_transaction(*, registry=None):
    db = _connect_for_write(registry)
    try:
        db.execute('BEGIN IMMEDIATE')
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def record_deleted_id(user_id: str, *, registry=None) -> None:
    if not isinstance(user_id, str) or not user_id or len(user_id) > 128:
        raise ValueError('Invalid internal user ID')
    with _write_transaction(registry=registry) as db:
        db.execute('INSERT OR IGNORE INTO deleted_users (user_id,recorded_at) VALUES (?,?)',
                   (user_id, int(time.time())))
    # A committed separate journal entry precedes irreversible cleanup.


def deleted_ids(*, registry=None) -> set[str]:
    path = _path(registry)
    if not path.is_file():
        raise FileNotFoundError('Independent deletion registry is missing')
    if path.stat().st_mode & 0o077:
        raise ValueError('Deletion registry permissions must be private')
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('PRAGMA query_only=ON')
        if not db.execute('SELECT 1 FROM sqlite_master WHERE type="table" AND name="deleted_users"').fetchone():
            raise ValueError('Invalid deletion registry schema')
        if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('Deletion registry integrity check failed')
        rows = db.execute('SELECT user_id FROM deleted_users').fetchall()
    return {r[0] for r in rows}


def contains_deleted_id(user_id: str, *, registry=None) -> bool:
    return user_id in deleted_ids(registry=registry)


def seed_from_current_accounts(accounts_db: Path, *, registry=None) -> int:
    """Import existing tombstones/in-progress deletions from trusted live DB.

    Run once before enabling deletion, then protect the independent registry.
    Never seed from an arbitrary old backup in place of current live state.
    """
    source = Path(accounts_db).absolute()
    if source.is_symlink() or not source.is_file():
        raise ValueError('Trusted current accounts database not found')
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('PRAGMA query_only=ON')
        names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'deleted_account_ids' not in names or 'users' not in names:
            raise ValueError('Current accounts DB lacks account deletion schema')
        tombstones = {r[0] for r in db.execute('SELECT user_id FROM deleted_account_ids')}
        deleting = {r[0] for r in db.execute("SELECT id FROM users WHERE deletion_state='deleting'")}
        ids = tombstones | deleting
    with _write_transaction(registry=registry) as registry_db:
        registry_db.executemany(
            'INSERT OR IGNORE INTO deleted_users (user_id,recorded_at) VALUES (?,?)',
            ((uid, int(time.time())) for uid in ids),
        )
    return len(ids)
