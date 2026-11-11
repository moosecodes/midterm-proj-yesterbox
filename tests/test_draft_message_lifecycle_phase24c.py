"""Step 2.4C regression: new incoming messages may be replied to safely.

All tests use an isolated SQLite DB; no Gmail or OpenAI calls.
"""
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from api import draft_ledger, draft_review


@pytest.fixture(autouse=True)
def isolated_ledger(tmp_path, monkeypatch):
    monkeypatch.setenv('YESTERBOX_DRAFT_LEDGER_DB', str(tmp_path / 'approval.sqlite3'))
    monkeypatch.setenv('YESTERBOX_ACCOUNTS_DB', str(tmp_path / 'accounts.sqlite3'))


def context(current='bbbbbbbbbbbbbbbb', old='aaaaaaaaaaaaaaaa', *, same_time=False):
    return {
        'thread_id': 'threadA', 'message_id': current,
        'thread_messages': [
            {'id': old, 'internalDate': '100'},
            {'id': current, 'internalDate': '100' if same_time else '200'},
        ],
    }


def test_saved_old_message_permits_new_message_and_retains_history():
    op = draft_ledger.reserve('user1', 'threadA', 'aaaaaaaaaaaaaaaa')
    draft_ledger.mark_saved('user1', 'threadA', op, 'draft-old')
    draft_review._allow_new_message_approval('user1', context())
    new_op = draft_ledger.reserve('user1', 'threadA', 'bbbbbbbbbbbbbbbb')
    assert new_op and new_op != op
    draft_ledger.mark_saved('user1', 'threadA', new_op, 'draft-new')
    rows = draft_ledger.approvals_in_thread('user1', 'threadA')
    assert {r['message_id'] for r in rows} == {'aaaaaaaaaaaaaaaa', 'bbbbbbbbbbbbbbbb'}
    assert all(r['status'] == 'saved' for r in rows)
    assert draft_ledger.reserve('user1', 'threadA', 'aaaaaaaaaaaaaaaa') is None
    assert draft_ledger.reserve('user1', 'threadA', 'bbbbbbbbbbbbbbbb') is None


@pytest.mark.parametrize('state', ['pending', 'uncertain'])
def test_unresolved_prior_save_blocks_new_message(state):
    op = draft_ledger.reserve('user1', 'threadA', 'aaaaaaaaaaaaaaaa')
    if state == 'uncertain':
        draft_ledger.mark_uncertain('user1', 'threadA', op)
    with pytest.raises(HTTPException) as exc:
        draft_review._allow_new_message_approval('user1', context())
    assert exc.value.status_code == 409
    assert draft_ledger.reserve('user1', 'threadA', 'bbbbbbbbbbbbbbbb') is None


def test_saved_same_or_nonnewer_message_blocked():
    op = draft_ledger.reserve('user1', 'threadA', 'aaaaaaaaaaaaaaaa')
    draft_ledger.mark_saved('user1', 'threadA', op, 'draft-old')
    with pytest.raises(HTTPException) as same:
        draft_review._allow_new_message_approval('user1', {
            'thread_id': 'threadA', 'message_id': 'aaaaaaaaaaaaaaaa',
            'thread_messages': [{'id': 'aaaaaaaaaaaaaaaa', 'internalDate': '100'}],
        })
    assert same.value.status_code == 409
    with pytest.raises(HTTPException) as equal_time:
        draft_review._allow_new_message_approval('user1', context(same_time=True))
    assert equal_time.value.status_code == 409


def test_missing_previous_message_fails_closed():
    op = draft_ledger.reserve('user1', 'threadA', 'aaaaaaaaaaaaaaaa')
    draft_ledger.mark_saved('user1', 'threadA', op, 'draft-old')
    with pytest.raises(HTTPException) as exc:
        draft_review._allow_new_message_approval('user1', {
            'thread_id': 'threadA', 'message_id': 'bbbbbbbbbbbbbbbb',
            'thread_messages': [{'id': 'bbbbbbbbbbbbbbbb', 'internalDate': '200'}],
        })
    assert exc.value.status_code == 409


def test_legacy_ledger_migrates_without_deleting_history():
    # Create legacy schema through the compatibility connection.
    with draft_ledger._connection() as db:
        db.execute('''INSERT INTO draft_approvals
            (user_id,thread_id,message_id,operation_id,status,draft_id,approved_at,updated_at)
            VALUES ('olduser','oldthread','aaaaaaaaaaaaaaaa','oldop','saved','old-draft',1,1)''')
    migrated = draft_ledger.approvals_in_thread('olduser', 'oldthread')
    assert migrated[0]['draft_id'] == 'old-draft'
    with draft_ledger._connection() as db:
        assert db.execute('SELECT COUNT(*) FROM draft_approvals').fetchone()[0] == 1
    assert draft_ledger.approvals_in_thread('otheruser', 'oldthread') == []


def test_user_and_thread_isolation():
    op = draft_ledger.reserve('user1', 'threadA', 'aaaaaaaaaaaaaaaa')
    assert op
    assert draft_ledger.reserve('user2', 'threadA', 'aaaaaaaaaaaaaaaa')
    assert draft_ledger.reserve('user1', 'threadB', 'aaaaaaaaaaaaaaaa')


def test_no_automatic_gmail_sending_source():
    from pathlib import Path
    source = Path(draft_review.__file__).read_text()
    assert 'messages().send(' not in source
    assert 'drafts().send(' not in source
