"""A spending-limit stop must fail the job by name, not look like a finished run.

No network and no credentials required.
"""
import pandas as pd
import pytest

import inbox_assessment
from api.jobs import create_job, get_job
from api.metrics import SAFE_ERROR_CODES, summarize_jobs
from api.quota import BudgetConfigurationError, BudgetExceeded
from api.worker import _failure_policy, run_once


@pytest.fixture
def job_db(monkeypatch, tmp_path):
    monkeypatch.setenv('YESTERBOX_JOBS_DB', str(tmp_path / 'jobs.sqlite3'))
    monkeypatch.setenv('YESTERBOX_DISABLE_CACHE', '1')


def _frame(count=3):
    rows = [{
        'email_id': f'm{i}', 'subject': 's', 'sender': 'a@example.com', 'body': 'b',
        'main_recipient': 'me@example.com', 'date_received': '11/12/2026',
        'gmail_thread_id': f't{i}',
    } for i in range(count)]
    return pd.DataFrame(rows).set_index('email_id')


@pytest.mark.parametrize(('error', 'code'), [
    (BudgetExceeded('limit'), 'ai_budget_exceeded'),
    (BudgetConfigurationError('config'), 'ai_budget_unavailable'),
])
def test_budget_errors_are_named_and_not_retried(error, code):
    assert _failure_policy(error) == (code, False)
    assert code in SAFE_ERROR_CODES


def test_assess_inbox_stops_on_budget_error(monkeypatch, job_db):
    calls = []

    def assess(row):
        calls.append(row.name)
        raise BudgetExceeded('limit')

    monkeypatch.setattr(inbox_assessment, 'assess_email', assess)
    with pytest.raises(BudgetExceeded):
        inbox_assessment.assess_inbox(_frame(), mailbox_email='me@example.com')
    # The remaining messages are not attempted: each would fail the same way.
    assert calls == ['m0']


def test_assess_inbox_still_skips_ordinary_failures(monkeypatch, job_db):
    def assess(row):
        raise ValueError('bad model output')

    monkeypatch.setattr(inbox_assessment, 'assess_email', assess)
    assert inbox_assessment.assess_inbox(_frame(), mailbox_email='me@example.com') == {}


def test_job_fails_with_budget_code(monkeypatch, job_db):
    monkeypatch.setattr(inbox_assessment, 'assess_email',
                        lambda row: (_ for _ in ()).throw(BudgetExceeded('limit')))
    ident = create_job()['id']
    run_once(lambda: inbox_assessment.assess_inbox(_frame(), mailbox_email='me@example.com'))
    job = get_job(ident)
    assert job['status'] == 'failed'
    assert job['error_code'] == 'ai_budget_exceeded'
    assert job['attempts'] == 1
    assert job['result'] is None


def test_metrics_report_budget_and_google_codes_by_name():
    rows = [
        {'status': 'failed', 'error_code': code, 'attempts': 1,
         'created_at': '2026-11-12T00:00:00+00:00', 'updated_at': '2026-11-12T00:00:01+00:00',
         'result_json': None}
        for code in ('ai_budget_exceeded', 'google_authorization_expired', 'something-unexpected')
    ]
    codes = summarize_jobs(rows)['safe_error_codes']
    assert codes == {'ai_budget_exceeded': 1, 'google_authorization_expired': 1, 'other': 1}
