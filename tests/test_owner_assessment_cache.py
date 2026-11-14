"""Multi-user assessments are cached per authenticated account, and only there.

No network and no real credentials required.
"""
import json
import sqlite3

import pandas as pd
import pytest
from cryptography.fernet import Fernet

import inbox_assessment
import yesterbox_ai
from api import account_store, assessment_store, data_export, google_disconnect, jobs
from api.quota import BudgetExceeded

MAILBOX = 'me@example.com'
VALID = {
    'category': yesterbox_ai.CATEGORIES[2], 'priority': 'low',
    'needs_reply': False, 'summary': 'A summary.',
    'recommended_action': 'No action required', 'deadline': None,
}


@pytest.fixture(autouse=True)
def stores(monkeypatch, tmp_path):
    monkeypatch.setenv('YESTERBOX_JOBS_DB', str(tmp_path / 'jobs.sqlite3'))
    monkeypatch.setenv('YESTERBOX_ACCOUNTS_DB', str(tmp_path / 'accounts.sqlite3'))
    monkeypatch.setenv('YESTERBOX_TOKEN_ENCRYPTION_KEY', Fernet.generate_key().decode())
    monkeypatch.setenv('YESTERBOX_MULTIUSER', '1')
    monkeypatch.delenv('YESTERBOX_DISABLE_CACHE', raising=False)
    # The unowned legacy cache must never be opened in multi-user mode.
    monkeypatch.setattr(inbox_assessment, 'AssessmentCache',
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError('legacy cache opened')))


def _account(sub):
    user_id = account_store.get_or_create_user(sub)
    account_store.store_credentials(user_id, json.dumps({'refresh_token': 'not-real'}))
    return user_id


def _frame(*bodies):
    rows = [{'email_id': f'm{i}', 'subject': 's', 'sender': 'a@example.com', 'body': body,
             'main_recipient': MAILBOX, 'date_received': '11/12/2026', 'gmail_thread_id': f't{i}'}
            for i, body in enumerate(bodies)]
    return pd.DataFrame(rows).set_index('email_id')


def _counting(monkeypatch, fail_from=None):
    calls = []

    def assess(row):
        if fail_from is not None and len(calls) >= fail_from:
            raise BudgetExceeded('limit')
        calls.append(row.name)
        return dict(VALID, summary=f'Summary of {row.name}.')

    monkeypatch.setattr(inbox_assessment, 'assess_email', assess)
    return calls


def _run(frame, owner):
    return inbox_assessment.assess_inbox(frame, mailbox_email=MAILBOX, owner_id=owner)


def test_second_run_only_pays_for_new_or_changed_messages(monkeypatch):
    owner = _account('sub-1')
    calls = _counting(monkeypatch)
    first = _run(_frame('one', 'two'), owner)
    assert calls == ['m0', 'm1']
    again = _run(_frame('one', 'two'), owner)
    assert calls == ['m0', 'm1'] and again == first
    _run(_frame('one', 'two EDITED', 'three'), owner)
    assert calls == ['m0', 'm1', 'm1', 'm2']


def test_cache_is_never_shared_between_accounts(monkeypatch):
    first, second = _account('sub-1'), _account('sub-2')
    calls = _counting(monkeypatch)
    _run(_frame('same'), first)
    _run(_frame('same'), second)
    assert calls == ['m0', 'm0']
    assert assessment_store.count_owner(first) == assessment_store.count_owner(second) == 1


def test_no_owner_means_no_cache_in_multiuser_mode(monkeypatch):
    calls = _counting(monkeypatch)
    inbox_assessment.assess_inbox(_frame('one'), mailbox_email=MAILBOX)
    inbox_assessment.assess_inbox(_frame('one'), mailbox_email=MAILBOX)
    assert calls == ['m0', 'm0']


def test_disable_flag_is_respected(monkeypatch):
    owner = _account('sub-1')
    monkeypatch.setenv('YESTERBOX_DISABLE_CACHE', '1')
    calls = _counting(monkeypatch)
    _run(_frame('one'), owner); _run(_frame('one'), owner)
    assert calls == ['m0', 'm0'] and assessment_store.count_owner(owner) == 0


def test_run_stopped_by_spending_limit_keeps_finished_work(monkeypatch):
    owner = _account('sub-1')
    _counting(monkeypatch, fail_from=2)
    with pytest.raises(BudgetExceeded):
        _run(_frame('one', 'two', 'three'), owner)
    assert assessment_store.count_owner(owner) == 2
    calls = _counting(monkeypatch)
    _run(_frame('one', 'two', 'three'), owner)
    assert calls == ['m2']


def test_only_validated_assessments_and_no_email_text_are_stored(monkeypatch, tmp_path):
    owner = _account('sub-1')
    _counting(monkeypatch)
    _run(_frame('PRIVATE BODY TEXT'), owner)
    with sqlite3.connect(tmp_path / 'jobs.sqlite3') as db:
        rows = db.execute('SELECT owner_id, cache_key, payload FROM assessment_cache').fetchall()
    assert len(rows) == 1 and rows[0][0] == owner
    assert set(json.loads(rows[0][2])) == set(VALID)
    assert 'PRIVATE BODY TEXT' not in ''.join(map(str, rows[0]))
    # A tampered row is discarded rather than trusted.
    with sqlite3.connect(tmp_path / 'jobs.sqlite3') as db:
        db.execute("UPDATE assessment_cache SET payload='{\"priority\": \"urgent!!\"}'")
    calls = _counting(monkeypatch)
    _run(_frame('PRIVATE BODY TEXT'), owner)
    assert calls == ['m0']


def test_disconnect_clears_cache_and_blocks_late_writes(monkeypatch):
    owner, other = _account('sub-1'), _account('sub-2')
    _counting(monkeypatch)
    frame = _frame('one')
    _run(frame, owner); _run(frame, other)
    in_flight = assessment_store.OwnerAssessmentCache(owner, MAILBOX)
    monkeypatch.setattr(google_disconnect, '_revoke_google_token', lambda credentials: True)
    google_disconnect.disconnect_account(owner)
    assert assessment_store.count_owner(owner) == 0
    assert assessment_store.count_owner(other) == 1
    # A job that was mid-run when the owner disconnected cannot refill it.
    assert in_flight.put('m0', frame.loc['m0'], dict(VALID)) is False
    assert assessment_store.count_owner(owner) == 0


def test_account_being_deleted_cannot_gain_cache_rows(monkeypatch):
    owner = _account('sub-1')
    cache = assessment_store.OwnerAssessmentCache(owner, MAILBOX)
    assert account_store.mark_account_deleting(owner) is True
    with pytest.raises(account_store.AccountDeletionInProgress):
        cache.put('m0', _frame('one').loc['m0'], dict(VALID))
    # assess_inbox treats that as a nonfatal cache failure.
    calls = _counting(monkeypatch)
    assert list(_run(_frame('one'), owner)) == ['m0'] and calls == ['m0']
    assert assessment_store.count_owner(owner) == 0


def test_old_rows_expire(monkeypatch):
    owner = _account('sub-1')
    _counting(monkeypatch)
    _run(_frame('one'), owner)
    with jobs._db() as con:
        con.execute('UPDATE assessment_cache SET created_utc=created_utc-?',
                    (assessment_store.RETENTION_SECONDS + 60,))
    assessment_store.OwnerAssessmentCache(owner, MAILBOX)
    assert assessment_store.count_owner(owner) == 0


def test_export_includes_only_this_owners_cached_assessments(monkeypatch):
    owner, other = _account('sub-1'), _account('sub-2')
    _counting(monkeypatch)
    _run(_frame('one', 'two'), owner); _run(_frame('other'), other)
    exported = json.loads(data_export.build_account_export(owner))
    assert len(exported['cached_assessments']) == 2
    assert {item['assessment']['summary'] for item in exported['cached_assessments']} == {
        'Summary of m0.', 'Summary of m1.'}


def test_deletion_covers_the_cache_table():
    import inspect
    from api import account_delete
    source = inspect.getsource(account_delete)
    assert source.count("('assessment_cache', 'owner_id')") == 2


def test_worker_passes_the_authenticated_owner(monkeypatch):
    import api.main as main
    import api.tenant as tenant
    from api import worker
    seen = {}

    def reader(service, owner_id=None):
        seen['owner'] = owner_id
        return MAILBOX, pd.DataFrame(), {}

    monkeypatch.setattr(tenant, 'user_gmail_service', lambda user_id: object())
    monkeypatch.setattr(main, 'assessment_reader', reader)
    worker.execute_assessment_job('owner-42')
    assert seen == {'owner': 'owner-42'}
