"""Phase 1.3: no network and no credentials required."""
import logging

import pytest
from fastapi import HTTPException
from api.jobs import create_job, get_job
from api.worker import run_once


@pytest.fixture
def job_db(monkeypatch, tmp_path):
    monkeypatch.setenv('YESTERBOX_JOBS_DB', str(tmp_path / 'jobs.sqlite3'))


def _fails(exc):
    def processor():
        raise exc
    return processor


@pytest.mark.parametrize(('status', 'expected'), [
    (403, 'google_not_connected'),
    (409, 'google_connection_invalid'),
    (503, 'google_credentials_unavailable'),
])
def test_actionable_nonretryable_http_errors(job_db, status, expected):
    ident = create_job()['id']
    run_once(_fails(HTTPException(status, detail='secret: 123')))
    job = get_job(ident)
    assert job['status'] == 'failed'
    assert job['attempts'] == 1
    assert job['error_code'] == expected
    assert 'secret' not in str(job)


@pytest.mark.parametrize(('status', 'expected'), [
    (401, 'google_authorization_expired'),
    (403, 'google_access_denied'),
    (429, 'temporary_failure'),
    (503, 'temporary_failure'),
])
def test_google_http_statuses(job_db, status, expected):
    class GoogleAPIError(Exception):
        def __init__(self):
            super().__init__('private response body')
            self.resp = type('Response', (), {'status': status})()
    ident = create_job()['id']
    run_once(_fails(GoogleAPIError()))
    job = get_job(ident)
    assert job['error_code'] == expected
    assert job['status'] == ('queued' if expected == 'temporary_failure' else 'failed')
    assert 'private' not in str(job)


def test_no_exception_message_in_logs_or_job(job_db, caplog):
    ident = create_job()['id']
    with caplog.at_level(logging.ERROR, logger='api.worker'):
        run_once(_fails(RuntimeError('SENSITIVE GMAIL BODY oauth-token')))
    assert 'SENSITIVE' not in caplog.text
    assert 'oauth-token' not in caplog.text
    assert 'SENSITIVE' not in str(get_job(ident))
    assert get_job(ident)['error_code'] == 'assessment_failed'


def test_no_retry_on_invalid_credentials(job_db):
    ident = create_job()['id']
    run_once(_fails(HTTPException(503, detail='Stored Google credentials cannot be decrypted')))
    assert get_job(ident)['status'] == 'failed'
    assert get_job(ident)['error_code'] == 'google_credentials_unavailable'
