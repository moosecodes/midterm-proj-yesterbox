"""Offline worker lease tests. No Gmail, network, or OpenAI."""
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
from api.jobs import create_job, claim_next, get_job, recover_stale, renew_lease, finish_job
from api.worker import run_once, run_forever


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    path = tmp_path / 'jobs.sqlite3'
    monkeypatch.setenv('YESTERBOX_JOBS_DB', str(path))
    return path


def test_renewal_extends_lease_and_fences_old_token(isolated):
    ident = create_job()['id']
    _, token = claim_next(with_token=True)
    prior = get_job(ident)['lease_until']
    future = datetime.now(timezone.utc) + timedelta(minutes=1)
    assert renew_lease(ident, claim_token=token, now=future)
    assert get_job(ident)['lease_until'] > prior
    assert not renew_lease(ident, claim_token='wrong-token')
    finish_job(ident, result={'ok': True}, claim_token=token)
    assert not renew_lease(ident, claim_token=token)


def test_heartbeat_keeps_long_job_owned(isolated, monkeypatch):
    import api.worker as worker
    # Fast heartbeats, and a deliberately expired lease repaired by heartbeat.
    did_renew = threading.Event()
    original = worker.renew_lease

    def recording_renew(*a, **kw):
        result = original(*a, **kw)
        did_renew.set()
        return result

    monkeypatch.setattr(worker, 'renew_lease', recording_renew)
    ident = create_job()['id']

    def slow_processor():
        assert did_renew.wait(2)
        assert recover_stale() == 0
        return {'ok': True}

    assert run_once(slow_processor, heartbeat_interval=0.01) == ident
    assert get_job(ident)['result'] == {'ok': True}


def test_superseded_worker_cannot_overwrite_recovery(isolated):
    ident = create_job()['id']
    _, old_token = claim_next(with_token=True)
    with sqlite3.connect(isolated) as con:
        con.execute('UPDATE jobs SET lease_until=? WHERE id=?',
                    ('2000-01-01T00:00:00+00:00', ident))
    assert recover_stale() == 1
    _, fresh_token = claim_next(with_token=True)
    assert not renew_lease(ident, claim_token=old_token)
    with pytest.raises(ValueError):
        finish_job(ident, result={'stale': True}, claim_token=old_token)
    finish_job(ident, result={'fresh': True}, claim_token=fresh_token)
    assert get_job(ident)['result'] == {'fresh': True}


def test_polling_worker_picks_up_job(isolated):
    ident = create_job()['id']
    stop = threading.Event()
    processed = []

    def processor():
        processed.append(ident)
        stop.set()
        return {'ok': True}

    run_forever(processor=processor, interval=0.01, stop_event=stop)
    assert processed == [ident]
    assert get_job(ident)['status'] == 'completed'


def test_polling_rejects_invalid_interval(isolated):
    with pytest.raises(ValueError):
        run_forever(interval=0)
