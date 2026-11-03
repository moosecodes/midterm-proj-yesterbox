"""No external requests or accounts are used by these tests."""
from datetime import datetime, timedelta, timezone
from api.metrics import summarize_jobs, metrics
from api import jobs

NOW = datetime(2026, 11, 3, 18, 0, tzinfo=timezone.utc)
def row(status, *, start=10, end=5, attempts=1, error_code=None, result=None):
    import json
    return {
        'status': status, 'attempts': attempts, 'error_code': error_code,
        'created_at': (NOW - timedelta(minutes=start)).isoformat(),
        'updated_at': (NOW - timedelta(minutes=end)).isoformat(),
        'result_json': json.dumps(result) if result else None,
    }

def test_no_jobs():
    r = summarize_jobs([], now=NOW)
    assert r['terminal_jobs'] == 0 and r['failure_rate'] is None
    assert r['end_to_end_seconds']['p50'] is None

def test_metrics_are_aggregated_without_raw_results():
    r = summarize_jobs([
        row('completed', result={'assessed': 3, 'failed': 1, 'assessments': [{'summary': 'PRIVATE'}]}),
        row('failed', attempts=3, error_code='assessment_failed'),
        row('queued', start=1, end=1),
    ], now=NOW)
    assert r['failure_rate'] == .5
    assert r['total_assessed_messages'] == 3
    assert r['total_failed_messages'] == 1
    assert r['retrying_or_retried'] == 1
    assert r['end_to_end_seconds']['p50'] == 300.0
    assert 'PRIVATE' not in str(r)

def test_unknown_error_is_not_exposed():
    r = summarize_jobs([row('failed', error_code='email body is secret')], now=NOW)
    assert r['safe_error_codes'] == {'other': 1}
    assert 'secret' not in str(r)

def test_account_scope(monkeypatch, tmp_path):
    monkeypatch.setenv('YESTERBOX_JOBS_DB', str(tmp_path / 'jobs.sqlite3'))
    jobs.create_job(owner_id='account-a')
    jobs.create_job(owner_id='account-b')
    a = metrics(user_id='account-a')
    b = metrics(user_id='account-b')
    assert a['sample_size'] == 1 and b['sample_size'] == 1
    assert metrics(user_id='account-c')['sample_size'] == 0
