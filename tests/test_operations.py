import os
import sqlite3
from pathlib import Path
from fastapi import FastAPI
from fastapi.testclient import TestClient
from api.operations import install_operations, record_heartbeat, worker_is_fresh, readiness


def test_worker_freshness(tmp_path, monkeypatch):
    monkeypatch.setenv('YESTERBOX_WORKER_STATE_DB', str(tmp_path / 'state.db'))
    assert not worker_is_fresh()
    record_heartbeat('tenant')
    assert worker_is_fresh('tenant')
    assert not worker_is_fresh('legacy')


def test_invalid_heartbeat_name():
    import pytest
    with pytest.raises(ValueError):
        record_heartbeat('someone@example.com')


def test_ready_endpoint(tmp_path, monkeypatch):
    monkeypatch.setenv('YESTERBOX_WORKER_STATE_DB', str(tmp_path / 'state.db'))
    monkeypatch.setenv('YESTERBOX_JOBS_DB', str(tmp_path / 'jobs.db'))
    monkeypatch.setenv('YESTERBOX_MULTIUSER', '1')
    app = FastAPI()
    install_operations(app)
    install_operations(app)
    client = TestClient(app)
    assert client.get('/ready').status_code == 503
    record_heartbeat('tenant')
    response = client.get('/ready')
    assert response.status_code == 200
    assert response.json()['status'] == 'ready'



def test_ready_worker_optional(tmp_path, monkeypatch):
    monkeypatch.setenv('YESTERBOX_WORKER_STATE_DB', str(tmp_path / 'state.db'))
    monkeypatch.setenv('YESTERBOX_JOBS_DB', str(tmp_path / 'jobs.db'))
    monkeypatch.setenv('YESTERBOX_READINESS_REQUIRE_WORKER', '0')
    app = FastAPI()
    install_operations(app)
    assert TestClient(app).get('/ready').status_code == 200


def test_install_operations_is_idempotent(monkeypatch):
    app = FastAPI()
    original_include = app.include_router
    invocations = []

    def spy_include(router, *args, **kwargs):
        invocations.append(router)
        return original_include(router, *args, **kwargs)

    monkeypatch.setattr(app, 'include_router', spy_include)
    install_operations(app)
    install_operations(app)
    assert len(invocations) == 1
    assert getattr(app.state, '_yesterbox_operations_installed') is True
