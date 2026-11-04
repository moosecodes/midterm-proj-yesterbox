"""Operational checks for Yesterbox. No secrets or user content in responses."""
import os
import sqlite3
import time
from pathlib import Path
from fastapi import APIRouter, HTTPException

router = APIRouter(tags=['operations'])
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STATE = ROOT / '.yesterbox_cache' / 'worker_state.sqlite3'

def state_path():
    return Path(os.environ.get('YESTERBOX_WORKER_STATE_DB', str(DEFAULT_STATE)))

def _connection():
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=5)
    con.execute('PRAGMA busy_timeout=5000')
    con.execute('CREATE TABLE IF NOT EXISTS worker_heartbeats (name TEXT PRIMARY KEY, seen_at REAL NOT NULL)')
    return con

def record_heartbeat(name='tenant'):
    if name not in ('tenant', 'legacy'):
        raise ValueError('Unsupported worker type')
    with _connection() as con:
        con.execute('INSERT INTO worker_heartbeats(name, seen_at) VALUES (?,?) '
                    'ON CONFLICT(name) DO UPDATE SET seen_at=excluded.seen_at', (name, time.time()))

def worker_is_fresh(name='tenant', *, max_age=90, now=None):
    with _connection() as con:
        row = con.execute('SELECT seen_at FROM worker_heartbeats WHERE name=?', (name,)).fetchone()
    age = (time.time() if now is None else now) - row[0] if row else None
    return age is not None and 0 <= age <= max_age

def _jobs_db_ok():
    # Exercise the real jobs database location and schema, not a standalone test DB.
    from api.jobs import _db
    with _db() as con:
        con.execute('SELECT COUNT(*) FROM jobs').fetchone()

def readiness(*, require_worker=True):
    checks = {'jobs_db': False, 'worker': False}
    try:
        _jobs_db_ok()
        checks['jobs_db'] = True
    except (OSError, sqlite3.Error):
        pass
    try:
        checks['worker'] = worker_is_fresh('tenant' if os.getenv('YESTERBOX_MULTIUSER') == '1' else 'legacy')
    except (OSError, sqlite3.Error):
        pass
    ready = checks['jobs_db'] and (checks['worker'] or not require_worker)
    return {'status': 'ready' if ready else 'not_ready', 'checks': checks}

@router.get('/ready')
def ready():
    result = readiness(require_worker=os.getenv('YESTERBOX_READINESS_REQUIRE_WORKER', '1') == '1')
    if result['status'] != 'ready':
        raise HTTPException(status_code=503, detail=result)
    return result

def install_operations(app):
    """Register operational endpoints once per application instance."""
    if getattr(app.state, '_yesterbox_operations_installed', False):
        return
    app.include_router(router)
    app.state._yesterbox_operations_installed = True
