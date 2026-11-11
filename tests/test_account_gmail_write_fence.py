"""Offline concurrency regressions for account deletion vs Gmail draft writes.

Fake Gmail only, synthetic accounts. No external services or production DBs.
"""
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException

from api import account_store, draft_review, draft_ledger, local_drafts, jobs

MESSAGE = '18abcdef0123456'
THREAD = 'thread-fixture'


@pytest.fixture
def env(tmp_path, monkeypatch):
    for key, name in {
        'YESTERBOX_ACCOUNTS_DB': 'accounts.sqlite3',
        'YESTERBOX_DRAFT_LEDGER_DB': 'drafts.sqlite3',
        'YESTERBOX_JOBS_DB': 'jobs.sqlite3',
    }.items():
        monkeypatch.setenv(key, str(tmp_path / name))
    monkeypatch.setenv('YESTERBOX_TOKEN_ENCRYPTION_KEY', Fernet.generate_key().decode())
    monkeypatch.setattr(draft_review, 'require_csrf', lambda req: None)
    alice = account_store.get_or_create_user('fixture-alice')
    bob = account_store.get_or_create_user('fixture-bob')
    return alice, bob, tmp_path


class Operation:
    def __init__(self, data, *, started=None, release=None, on_run=None):
        self.data = data
        self.started = started
        self.release = release
        self.on_run = on_run

    def execute(self, **kw):
        if self.on_run:
            self.on_run(kw)
        if self.started:
            self.started.set()
        if self.release:
            if not self.release.wait(5):
                raise AssertionError('Gmail mock was not released')
        return self.data


class FakeGmail:
    def __init__(self, *, update=False, started=None, release=None):
        self.has_draft = update
        self.started = started
        self.release = release
        self.writes = []

    def users(self): return self
    def messages(self): return self
    def threads(self): return self
    def drafts(self): return self

    def get(self, **kwargs):
        if kwargs.get('id') == 'draft-fixture':
            return Operation({'id': 'draft-fixture', 'message': {'threadId': THREAD}})
        if kwargs.get('format') == 'full':
            return Operation({
                'id': MESSAGE, 'threadId': THREAD, 'labelIds': ['INBOX'],
                'payload': {'headers': [
                    {'name': 'From', 'value': 'Alice <alice@example.invalid>'},
                    {'name': 'To', 'value': 'me@example.invalid'},
                    {'name': 'Subject', 'value': 'Review'},
                    {'name': 'Message-ID', 'value': '<fixture@example.invalid>'},
                ]},
            })
        return Operation({'messages': [{'id': MESSAGE, 'internalDate': '100'}]})

    def getProfile(self, **kwargs):
        return Operation({'emailAddress': 'me@example.invalid'})

    def list(self, **kwargs):
        drafts = ([{'id': 'draft-fixture', 'message': {'threadId': THREAD}}]
                  if self.has_draft else [])
        return Operation({'drafts': drafts})

    @staticmethod
    def _check_no_retry(kwargs):
        assert kwargs == {'num_retries': 0}

    def create(self, **kwargs):
        self.writes.append(('create', kwargs))
        return Operation({'id': 'draft-fixture'}, started=self.started,
                         release=self.release, on_run=self._check_no_retry)

    def update(self, **kwargs):
        self.writes.append(('update', kwargs))
        return Operation({'id': 'draft-fixture'}, started=self.started,
                         release=self.release, on_run=self._check_no_retry)


def _save(uid):
    return draft_review.save_draft(
        draft_review.SaveRequest(message_id=MESSAGE, body='Approved response', approved=True),
        SimpleNamespace(), uid,
    )


def _update(uid, revision):
    return draft_review.update_saved_draft(
        draft_review.SaveRequest(message_id=MESSAGE, body='Approved response',
                                 approved=True, revision=revision),
        SimpleNamespace(), uid,
    )


@pytest.mark.parametrize('kind', ['create', 'update'])
def test_deletion_waits_for_inflight_gmail_write(env, monkeypatch, kind):
    alice, _, _ = env
    started = threading.Event()
    release = threading.Event()
    invoked_delete = threading.Event()
    gmail = FakeGmail(update=(kind == 'update'), started=started, release=release)
    monkeypatch.setattr(draft_review, 'user_gmail_service', lambda uid: gmail)
    if kind == 'update':
        operation = draft_ledger.reserve(alice, THREAD, MESSAGE)
        draft_ledger.mark_saved(alice, THREAD, operation, 'draft-fixture')
        revision = local_drafts.replace_generated(
            alice, MESSAGE, 'alice@example.invalid', 'Re: Review', 'Approved response'
        )
    with ThreadPoolExecutor(max_workers=2) as pool:
        writer = pool.submit(_save if kind == 'create' else _update,
                             alice, *([] if kind == 'create' else [revision]))
        assert started.wait(3), 'Gmail write was not reached'

        def begin_delete():
            invoked_delete.set()
            return account_store.mark_account_deleting(alice)

        deletion = pool.submit(begin_delete)
        assert invoked_delete.wait(2)
        time.sleep(0.15)
        assert not deletion.done(), 'Deletion crossed the barrier while Gmail was in flight'
        with account_store._db() as db:
            state = db.execute('SELECT deletion_state FROM users WHERE id=?',
                               (alice,)).fetchone()[0]
            assert state == 'active'
        release.set()
        result = writer.result(timeout=5)
        assert result['saved'] is True
        assert deletion.result(timeout=5) is True

    assert [name for name, _ in gmail.writes] == [kind]
    assert account_store.account_is_usable(alice) is False
    with pytest.raises(HTTPException) as error:
        (_save(alice) if kind == 'create' else _update(alice, revision))
    assert error.value.status_code == 409
    assert len(gmail.writes) == 1


def test_new_gmail_write_rejected_when_account_already_deleting(env, monkeypatch):
    alice, _, _ = env
    gmail = FakeGmail()
    monkeypatch.setattr(draft_review, 'user_gmail_service', lambda uid: gmail)
    assert account_store.mark_account_deleting(alice)
    with pytest.raises(HTTPException) as error:
        _save(alice)
    assert error.value.status_code == 409
    assert gmail.writes == []
    assert draft_ledger.approvals_in_thread(alice, THREAD) == []


def test_per_user_lock_does_not_block_other_user(env):
    alice, bob, _ = env
    with account_store.gmail_write_fence(alice):
        with account_store.gmail_write_fence(bob):
            assert account_store.account_is_usable(bob)


def test_job_result_and_retry_cannot_persist_after_delete_begins(env):
    alice, bob, _ = env
    record_a = jobs.create_job(owner_id=alice)
    record_b = jobs.create_job(owner_id=bob)
    claimed_id, token, owner = jobs.claim_next(owner_mode='tenant', with_token=True)
    assert (claimed_id, owner) == (record_a['id'], alice)
    assert account_store.mark_account_deleting(alice)
    with pytest.raises(ValueError, match='lease was lost'):
        jobs.finish_job(claimed_id, result={'sensitive': 'result'}, claim_token=token)
    with pytest.raises(ValueError, match='lease was lost'):
        jobs.retry_job(claimed_id, claim_token=token)
    with jobs._db() as db:
        assert db.execute('SELECT result_json FROM jobs WHERE id=?',
                          (claimed_id,)).fetchone()[0] is None
    assert jobs.get_owned_job(record_b['id'], bob) is not None


def test_file_fence_directory_must_be_private(env):
    alice, _, _ = env
    directory = account_store._gmail_fence_path(alice).parent
    directory.chmod(0o755)
    with pytest.raises(account_store.GmailWriteFenceUnavailable):
        with account_store.gmail_write_fence(alice):
            pass
    directory.chmod(0o700)


def test_file_fence_refuses_symlink_file(env):
    alice, _, root = env
    path = account_store._gmail_fence_path(alice)
    target = root / 'external.txt'
    target.write_text('untouched')
    path.symlink_to(target)
    with pytest.raises(account_store.GmailWriteFenceUnavailable):
        with account_store.gmail_write_fence(alice):
            pass
    assert target.read_text() == 'untouched'


def test_os_file_lock_interoperates_with_separate_process(env):
    alice, _, _ = env
    code = '''import sys
from api.account_store import gmail_write_fence
with gmail_write_fence(sys.argv[1]):
    print('LOCKED', flush=True)
    sys.stdin.readline()
'''
    child = subprocess.Popen(
        [sys.executable, '-c', code, alice],
        env=os.environ.copy(), cwd=Path(__file__).resolve().parent.parent,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdout.readline().strip() == 'LOCKED'
        completed = threading.Event()
        results = []

        def delete():
            results.append(account_store.mark_account_deleting(alice))
            completed.set()

        thread = threading.Thread(target=delete)
        thread.start()
        assert not completed.wait(0.15)
        assert account_store.account_is_usable(alice)
        child.stdin.write('\n')
        child.stdin.flush()
        assert child.wait(timeout=5) == 0, child.stderr.read()
        assert completed.wait(5)
        thread.join(timeout=5)
        assert results == [True]
        assert not account_store.account_is_usable(alice)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)
        child.stdin.close()
        child.stdout.close()
        child.stderr.close()


def test_busy_fence_does_not_mark_account_deleting(env, monkeypatch):
    alice, _, _ = env
    held = threading.Event()
    release = threading.Event()
    monkeypatch.setattr(account_store, 'GMAIL_FENCE_WAIT_SECONDS', 0.15)

    def hold_write():
        with account_store.gmail_write_fence(alice):
            held.set()
            assert release.wait(3)

    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(hold_write)
        assert held.wait(2)
        with pytest.raises(account_store.GmailWriteFenceUnavailable):
            account_store.mark_account_deleting(alice)
        assert account_store.account_is_usable(alice)
        release.set()
        worker.result(timeout=3)


def test_fence_failure_blocks_gmail_and_preserves_account(env, monkeypatch):
    alice, _, root = env
    gmail = FakeGmail()
    monkeypatch.setattr(draft_review, 'user_gmail_service', lambda uid: gmail)
    directory = account_store._gmail_fence_path(alice).parent
    directory.chmod(0o755)
    try:
        with pytest.raises(HTTPException) as error:
            _save(alice)
        assert error.value.status_code == 503
        assert gmail.writes == []
        with pytest.raises(account_store.GmailWriteFenceUnavailable):
            account_store.mark_account_deleting(alice)
        assert account_store.account_is_usable(alice)
    finally:
        directory.chmod(0o700)
