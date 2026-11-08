"""Offline reliability tests; no Gmail or OpenAI requests."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import tempfile

import pytest
from fastapi.testclient import TestClient
from api.main import app
from api.jobs import (create_job, get_job, claim_next, finish_job,
                      list_jobs, recover_stale, retry_job)
from api.worker import run_once


@pytest.fixture
def isolated(monkeypatch):
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / 'jobs.sqlite3'
        monkeypatch.setenv('YESTERBOX_JOBS_DB', str(db))
        monkeypatch.setenv('YESTERBOX_API_KEY', 'test-key')
        monkeypatch.setenv('YESTERBOX_MULTIUSER', '0')
        yield db


def test_history_metadata_and_auth(isolated):
    first = create_job()['id']
    second = create_job()['id']
    client = TestClient(app)
    assert client.get('/api/v1/jobs').status_code == 401
    response = client.get('/api/v1/jobs?limit=1&offset=0', headers={'X-API-Key': 'test-key'})
    assert response.status_code == 200
    assert len(response.json()['jobs']) == 1
    assert 'result' not in response.text
    assert 'claim_token' not in response.text
    assert client.get('/api/v1/jobs?limit=101', headers={'X-API-Key': 'test-key'}).status_code == 422
    assert {row['id'] for row in list_jobs(limit=2)} == {first, second}


def test_transient_retry_and_backoff(isolated):
    ident = create_job()['id']
    assert run_once(lambda: (_ for _ in ()).throw(TimeoutError('private'))) == ident
    job = get_job(ident)
    assert job['status'] == 'queued'
    assert job['attempts'] == 1
    assert job['error_code'] == 'temporary_failure'
    assert 'private' not in str(job)
    assert run_once(lambda: {}) is None  # backoff prevents immediate claim
    with sqlite3.connect(isolated) as con:
        con.execute('UPDATE jobs SET next_run_at=? WHERE id=?', ('2000-01-01T00:00:00+00:00', ident))
    assert run_once(lambda: (_ for _ in ()).throw(ConnectionError('private'))) == ident
    with sqlite3.connect(isolated) as con:
        con.execute('UPDATE jobs SET next_run_at=? WHERE id=?', ('2000-01-01T00:00:00+00:00', ident))
    assert run_once(lambda: (_ for _ in ()).throw(TimeoutError('private'))) == ident
    job = get_job(ident)
    assert job['status'] == 'failed'
    assert job['attempts'] == 3
    assert job['error_code'] == 'retry_exhausted'


def test_stale_lease_recovery_and_fencing(isolated):
    ident = create_job()['id']
    claimed_id, old_token = claim_next(with_token=True)
    assert claimed_id == ident
    with sqlite3.connect(isolated) as con:
        con.execute('UPDATE jobs SET lease_until=? WHERE id=?', ('2000-01-01T00:00:00+00:00', ident))
    assert recover_stale() == 1
    new_id, new_token = claim_next(with_token=True)
    assert new_id == ident and new_token != old_token
    with pytest.raises(ValueError):
        finish_job(ident, result={'stale': True}, claim_token=old_token)
    finish_job(ident, result={'ok': True}, claim_token=new_token)
    assert get_job(ident)['result'] == {'ok': True}


def test_existing_db_migration(isolated):
    with sqlite3.connect(isolated) as con:
        con.execute('''CREATE TABLE jobs (id TEXT PRIMARY KEY, kind TEXT NOT NULL,
            status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            result_json TEXT, error_code TEXT)''')
        con.execute("INSERT INTO jobs VALUES ('legacy','inbox_assessments','completed','old','old','{\"count\":5}',NULL)")
    assert get_job('legacy')['result']['count'] == 5
    assert 'attempts' in get_job('legacy')
    assert create_job()['status'] == 'queued'


def test_non_transient_still_fails_without_retry(isolated):
    ident = create_job()['id']
    run_once(lambda: (_ for _ in ()).throw(ValueError('private')))
    assert get_job(ident)['status'] == 'failed'
    assert get_job(ident)['error_code'] == 'assessment_failed'
