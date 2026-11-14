"""SQLite job queue. No Gmail tokens or raw email bodies are stored.

Jobs with an owner_id belong to one account and are only readable through the
owner-scoped helpers; jobs without one belong to the legacy single-user mode.
"""
import json
import os
import sqlite3
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4
from api.account_store import AccountDeletionInProgress

DEFAULT_PATH = Path(__file__).resolve().parent.parent / '.yesterbox_cache' / 'api_jobs.sqlite3'
MAX_ATTEMPTS = 3
LEASE_SECONDS = 300


def _now_dt():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.isoformat()


def _db():
    path = Path(os.environ.get('YESTERBOX_JOBS_DB', str(DEFAULT_PATH)))
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise RuntimeError('Refusing symlink jobs database')
    # New DB, WAL, and journal files should be private to the service user.
    # SQLite may open an existing file; restrict that file before connecting.
    if os.name == 'posix':
        if path.exists():
            path.chmod(0o600)
        previous_umask = os.umask(0o077)
        try:
            con = sqlite3.connect(path, timeout=20)
        finally:
            os.umask(previous_umask)
        path.chmod(0o600)
    else:
        con = sqlite3.connect(path, timeout=20)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA busy_timeout=20000')
    con.execute('''CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        result_json TEXT, error_code TEXT)''')
    # Non-destructive migration for existing local SQLite databases.
    columns = {row['name'] for row in con.execute('PRAGMA table_info(jobs)')}
    additions = {
        'attempts': 'INTEGER NOT NULL DEFAULT 0',
        'next_run_at': 'TEXT',
        'lease_until': 'TEXT',
        'claim_token': 'TEXT',
        'owner_id': 'TEXT',
    }
    for name, definition in additions.items():
        if name not in columns:
            con.execute(f'ALTER TABLE jobs ADD COLUMN {name} {definition}')
    # Owner-scoped assessment cache (see api.assessment_store). It lives here
    # so it shares this database's backup, export and deletion handling.
    con.execute('''CREATE TABLE IF NOT EXISTS assessment_cache (
        owner_id TEXT NOT NULL, cache_key TEXT NOT NULL,
        payload TEXT NOT NULL, created_utc INTEGER NOT NULL,
        PRIMARY KEY (owner_id, cache_key))''')
    con.commit()
    return con


def _public(row, *, include_result=True):
    item = dict(row)
    raw = item.pop('result_json')
    item.pop('claim_token', None)
    if include_result:
        item['result'] = json.loads(raw) if raw is not None else None
    return item


def create_job(*, owner_id=None):
    now = _iso(_now_dt())
    ident = str(uuid4())
    from contextlib import nullcontext
    from api.account_store import account_write_scope
    with (account_write_scope(owner_id) if owner_id else nullcontext()):
        with _db() as con:
            con.execute('INSERT INTO jobs (id,kind,status,created_at,updated_at,next_run_at,owner_id) VALUES (?,?,?,?,?,?,?)',
                        (ident, 'inbox_assessments', 'queued', now, now, now, owner_id))
    return get_job(ident)


def get_job(ident, *, owner_id=None):
    with _db() as con:
        row = con.execute('SELECT * FROM jobs WHERE id=? AND owner_id=?', (ident, owner_id)).fetchone() if owner_id is not None else con.execute('SELECT * FROM jobs WHERE id=?', (ident,)).fetchone()
    return _public(row) if row else None


def list_jobs(*, limit=25, offset=0, owner_id=None):
    if not (1 <= limit <= 100 and 0 <= offset <= 10000):
        raise ValueError('Invalid pagination')
    with _db() as con:
        rows = con.execute('''SELECT * FROM jobs WHERE owner_id=? ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?''', (owner_id, limit, offset)).fetchall() if owner_id is not None else con.execute('''SELECT * FROM jobs ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?''', (limit, offset)).fetchall()
    return [_public(row, include_result=False) for row in rows]


def recover_stale(*, now=None):
    """Recover abandoned leases; fence out any late result from old worker."""
    current = _iso(now or _now_dt())
    with _db() as con:
        con.execute('BEGIN IMMEDIATE')
        stale = con.execute('''SELECT id, attempts FROM jobs
            WHERE status='running' AND lease_until IS NOT NULL AND lease_until <= ?''', (current,)).fetchall()
        for row in stale:
            if row['attempts'] >= MAX_ATTEMPTS:
                con.execute('''UPDATE jobs SET status='failed', error_code='worker_interrupted',
                    lease_until=NULL, claim_token=NULL, updated_at=? WHERE id=?''', (current, row['id']))
            else:
                con.execute('''UPDATE jobs SET status='queued', error_code='worker_interrupted',
                    next_run_at=?, lease_until=NULL, claim_token=NULL, updated_at=? WHERE id=?''',
                    (current, current, row['id']))
    return len(stale)


def claim_next(*, with_token=False, now=None, owner_mode="legacy"):
    if owner_mode not in ("legacy", "tenant"):
        raise ValueError("Invalid worker mode")
    current_dt = now or _now_dt()
    current = _iso(current_dt)
    recover_stale(now=current_dt)
    with _db() as con:
        con.execute('BEGIN IMMEDIATE')
        ownership_clause = 'owner_id IS NOT NULL' if owner_mode == 'tenant' else 'owner_id IS NULL'
        row = con.execute(f'''SELECT id, owner_id FROM jobs WHERE status='queued'
            AND (next_run_at IS NULL OR next_run_at <= ?) AND {ownership_clause}
            ORDER BY created_at,id LIMIT 1''', (current,)).fetchone()
        if row is None:
            return None
        ident = row['id']
        token = str(uuid4())
        con.execute('''UPDATE jobs SET status='running', attempts=attempts+1,
            lease_until=?, claim_token=?, error_code=NULL, updated_at=? WHERE id=?''',
            (_iso(current_dt + timedelta(seconds=LEASE_SECONDS)), token, current, ident))
    return (ident, token, row['owner_id']) if with_token and owner_mode == 'tenant' else ((ident, token) if with_token else ident)


def _owner_for_job(ident):
    with _db() as con:
        row = con.execute('SELECT owner_id FROM jobs WHERE id=?', (ident,)).fetchone()
    return row['owner_id'] if row else None


def _owned_result_scope(ident):
    """Return the account guard for a tenant result, or no guard for legacy.

    The job update itself still requires its active claim token: if the row is
    swept between this lookup and the UPDATE, it cannot be recreated.
    """
    from api.account_store import account_write_scope
    owner_id = _owner_for_job(ident)
    return account_write_scope(owner_id) if owner_id else nullcontext()

def finish_job(ident, *, result=None, error_code=None, claim_token=None):
    status = 'failed' if error_code else 'completed'
    payload = json.dumps(result) if result is not None else None
    try:
        with _owned_result_scope(ident):
            with _db() as con:
                where = "id=? AND status='running'"
                args = [ident]
                if claim_token is not None:
                    where += ' AND claim_token=?'
                    args.append(claim_token)
                cursor = con.execute(f'''UPDATE jobs SET status=?, result_json=?, error_code=?,
                    lease_until=NULL, claim_token=NULL, updated_at=? WHERE {where}''',
                    [status, payload, error_code, _iso(_now_dt()), *args])
                if cursor.rowcount != 1:
                    raise ValueError('Job was not running or lease was lost')
    except AccountDeletionInProgress as exc:
        raise ValueError('Job was not running or lease was lost') from exc
    return get_job(ident)


def retry_job(ident, *, claim_token, now=None):
    """Bounded exponential retry; error text never enters the database."""
    current_dt = now or _now_dt()
    try:
        with _owned_result_scope(ident):
            with _db() as con:
                con.execute('BEGIN IMMEDIATE')
                row = con.execute('SELECT attempts FROM jobs WHERE id=? AND status=\'running\' AND claim_token=?',
                                  (ident, claim_token)).fetchone()
                if row is None:
                    raise ValueError('Job was not running or lease was lost')
                exhausted = row['attempts'] >= MAX_ATTEMPTS
                delay = min(60 * (2 ** (row['attempts'] - 1)), 3600)
                con.execute('''UPDATE jobs SET status=?, error_code=?, next_run_at=?,
                    lease_until=NULL, claim_token=NULL, updated_at=? WHERE id=?''',
                    ('failed' if exhausted else 'queued',
                     'retry_exhausted' if exhausted else 'temporary_failure',
                     None if exhausted else _iso(current_dt + timedelta(seconds=delay)),
                     _iso(current_dt), ident))
    except AccountDeletionInProgress as exc:
        raise ValueError('Job was not running or lease was lost') from exc
    return get_job(ident)


def renew_lease(ident, *, claim_token, now=None):
    """Extend only the active claim's lease; return False after recovery/loss.

    The UPDATE is conditional on the claim token, so an abandoned worker
    cannot extend a lease belonging to a replacement worker.
    """
    if not claim_token:
        raise ValueError('A claim token is required')
    current_dt = now or _now_dt()
    with _db() as con:
        cursor = con.execute('''UPDATE jobs SET lease_until=?, updated_at=?
            WHERE id=? AND status='running' AND claim_token=?''',
            (_iso(current_dt + timedelta(seconds=LEASE_SECONDS)),
             _iso(current_dt), ident, claim_token))
    return cursor.rowcount == 1


def get_owned_job(ident, owner_id):
    if not owner_id:
        raise ValueError('Owner is required')
    return get_job(ident, owner_id=owner_id)

def list_owned_jobs(owner_id, *, limit=25, offset=0):
    if not owner_id:
        raise ValueError('Owner is required')
    return list_jobs(limit=limit, offset=offset, owner_id=owner_id)


def cancel_owned_jobs(owner_id: str) -> int:
    """Fence a tenant's queued/running jobs while retaining historical jobs.

    Clearing the claim token ensures an in-flight worker cannot commit a result
    after cancellation via finish_job or retry_job.
    """
    if not isinstance(owner_id, str) or not owner_id:
        raise ValueError('Owner is required')
    now = _iso(_now_dt())
    with _db() as con:
        con.execute('BEGIN IMMEDIATE')
        cursor = con.execute('''UPDATE jobs SET status='failed',
            error_code='google_disconnected', result_json=NULL,
            next_run_at=NULL, lease_until=NULL, claim_token=NULL, updated_at=?
            WHERE owner_id=? AND status IN ('queued', 'running')''',
            (now, owner_id))
    return cursor.rowcount
