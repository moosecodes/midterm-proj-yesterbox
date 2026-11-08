"""Offline tests; do not access Gmail or OpenAI."""
import tempfile
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from api.main import app
from api.jobs import create_job, get_job
from api.worker import run_once


def test_job_workflow(monkeypatch):
    with tempfile.TemporaryDirectory() as td:
        monkeypatch.setenv('YESTERBOX_JOBS_DB', str(Path(td) / 'jobs.sqlite'))
        monkeypatch.setenv('YESTERBOX_API_KEY', 'test-secret')
        monkeypatch.setenv('YESTERBOX_MULTIUSER', '0')
        client = TestClient(app)
        headers = {'X-API-Key': 'test-secret'}
        response = client.post('/api/v1/jobs/assessments', headers=headers)
        assert response.status_code == 202
        ident = response.json()['id']
        assert response.json()['status'] == 'queued'
        assert client.get(f'/api/v1/jobs/{ident}', headers=headers).json()['status'] == 'queued'
        assert run_once(lambda: {'account': 'sample@example.org', 'count': 0, 'assessments': []}) == ident
        assert get_job(ident)['status'] == 'completed'
        assert get_job(ident)['result']['count'] == 0
        assert run_once(lambda: None) is None


def test_worker_failure_no_private_details(monkeypatch):
    with tempfile.TemporaryDirectory() as td:
        monkeypatch.setenv('YESTERBOX_JOBS_DB', str(Path(td) / 'jobs.sqlite'))
        ident = create_job()['id']
        def fail():
            raise RuntimeError('SENSITIVE TOKEN AND EMAIL BODY')
        run_once(fail)
        result = get_job(ident)
        assert result['status'] == 'failed'
        assert result['error_code'] == 'assessment_failed'
        assert 'SENSITIVE' not in str(result)


def test_auth_and_missing_job(monkeypatch):
    with tempfile.TemporaryDirectory() as td:
        monkeypatch.setenv('YESTERBOX_JOBS_DB', str(Path(td) / 'jobs.sqlite'))
        monkeypatch.setenv('YESTERBOX_API_KEY', 'test-secret')
        monkeypatch.setenv('YESTERBOX_MULTIUSER', '0')
        client = TestClient(app)
        assert client.post('/api/v1/jobs/assessments').status_code == 401
        assert client.get('/api/v1/jobs/missing', headers={'X-API-Key':'test-secret'}).status_code == 404
