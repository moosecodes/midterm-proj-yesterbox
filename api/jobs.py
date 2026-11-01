"""Durable, local-only metadata queue for read-only AI assessment jobs.

No email bodies, Gmail tokens, or credentials are persisted. A worker must be
run separately; HTTP requests never execute LLM work.
"""
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


DEFAULT_PATH = Path(__file__).resolve().parent.parent / '.yesterbox_cache' / 'api_jobs.sqlite3'


def _db():
    path = Path(os.environ.get('YESTERBOX_JOBS_DB', str(DEFAULT_PATH)))
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=20)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA busy_timeout=20000')
    con.execute('''CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        result_json TEXT, error_code TEXT)''')
    con.commit()
    return con


def _now():
    return datetime.now(timezone.utc).isoformat()


def _public(row):
    result = dict(row)
    raw = result.pop('result_json')
    result['result'] = json.loads(raw) if raw is not None else None
    return result


def create_job():
    now = _now()
    ident = str(uuid4())
    with _db() as con:
        con.execute('INSERT INTO jobs (id,kind,status,created_at,updated_at) VALUES (?,?,?,?,?)',
                    (ident, 'inbox_assessments', 'queued', now, now))
    return get_job(ident)


def get_job(ident):
    with _db() as con:
        row = con.execute('SELECT * FROM jobs WHERE id=?', (ident,)).fetchone()
    return _public(row) if row else None


def claim_next():
    """Atomically claim one queued job even with multiple worker processes."""
    with _db() as con:
        con.execute('BEGIN IMMEDIATE')
        row = con.execute("SELECT id FROM jobs WHERE status='queued' ORDER BY created_at,id LIMIT 1").fetchone()
        if row is None:
            return None
        ident = row['id']
        con.execute("UPDATE jobs SET status='running', updated_at=? WHERE id=? AND status='queued'", (_now(), ident))
    return ident


def finish_job(ident, *, result=None, error_code=None):
    status = 'failed' if error_code else 'completed'
    payload = json.dumps(result) if result is not None else None
    with _db() as con:
        cursor = con.execute('''UPDATE jobs SET status=?, result_json=?, error_code=?, updated_at=?
            WHERE id=? AND status='running' ''', (status, payload, error_code, _now(), ident))
        if cursor.rowcount != 1:
            raise ValueError('Job was not running')
    return get_job(ident)
