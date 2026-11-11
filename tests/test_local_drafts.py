"""Offline persistence, encryption, tenant isolation and stale-edit tests."""
from cryptography.fernet import Fernet
import pytest
from api import local_drafts


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv('YESTERBOX_DRAFT_LEDGER_DB', str(tmp_path / 'ledger.sqlite3'))
    monkeypatch.setenv('YESTERBOX_ACCOUNTS_DB', str(tmp_path / 'accounts.sqlite3'))
    monkeypatch.setenv('YESTERBOX_TOKEN_ENCRYPTION_KEY', Fernet.generate_key().decode())


def test_generation_replaces_one_encrypted_working_copy(monkeypatch, tmp_path):
    assert local_drafts.replace_generated('u1','m1','a@example.com','Re: One','FIRST') == 1
    assert local_drafts.replace_generated('u1','m1','a@example.com','Re: One','SECOND') == 2
    restored = local_drafts.load('u1','m1')
    assert restored['body'] == 'SECOND'
    assert restored['revision'] == 2
    assert restored['synced'] is False
    assert local_drafts.load('u2','m1') is None
    contents = (tmp_path / 'ledger.sqlite3').read_bytes()
    assert b'FIRST' not in contents and b'SECOND' not in contents
    assert b'a@example.com' not in contents


def test_late_editor_cannot_overwrite_new_generation():
    local_drafts.replace_generated('u1','m1','a@example.com','Re: One','FIRST')
    local_drafts.replace_generated('u1','m1','a@example.com','Re: One','NEWEST')
    with pytest.raises(local_drafts.RevisionConflict):
        local_drafts.update_body('u1','m1','OLD EDIT',1)
    assert local_drafts.load('u1','m1')['body'] == 'NEWEST'
    assert local_drafts.update_body('u1','m1','LATEST EDIT',2) == 3
    assert local_drafts.load('u1','m1')['body'] == 'LATEST EDIT'


def test_sync_marker_invalidated_by_edit_and_regenerate():
    local_drafts.replace_generated('u1','m1','a@example.com','Re: One','BODY')
    local_drafts.mark_synced('u1','m1',1)
    assert local_drafts.load('u1','m1')['synced'] is True
    local_drafts.update_body('u1','m1','EDITED',1)
    assert local_drafts.load('u1','m1')['synced'] is False
    local_drafts.mark_synced('u1','m1',1)
    assert local_drafts.load('u1','m1')['synced'] is False


def test_expired_working_draft_is_purged(monkeypatch):
    local_drafts.replace_generated('u1','m1','a@example.com','Re: One','BODY')
    monkeypatch.setattr(local_drafts.time, 'time', lambda: 4000000000)
    assert local_drafts.load('u1','m1') is None


def test_authenticated_working_reply_endpoints_are_tenant_scoped(monkeypatch):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from api import draft_review as review
    monkeypatch.setattr(review, 'require_csrf', lambda request: None)
    local_drafts.replace_generated('owner-a', '1234567890abcdef',
                                   'sender@example.org', 'Re: Test', 'LOCAL')
    response = review.get_working_draft('1234567890abcdef', 'owner-a')
    assert response['body'] == 'LOCAL'
    with pytest.raises(HTTPException) as error:
        review.get_working_draft('1234567890abcdef', 'owner-b')
    assert error.value.status_code == 404
    edited = review.edit_working_draft('1234567890abcdef',
        review.LocalEditRequest(body='EDITED', expected_revision=1),
        SimpleNamespace(), 'owner-a')
    assert edited['revision'] == 2
    assert review.get_working_draft('1234567890abcdef', 'owner-a')['body'] == 'EDITED'


def test_write_rejected_for_wrong_revision(monkeypatch):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from api import draft_review as review
    monkeypatch.setattr(review, 'require_csrf', lambda request: None)
    local_drafts.replace_generated('owner-a', '1234567890abcdef',
                                   'sender@example.org', 'Re: Test', 'LOCAL')
    with pytest.raises(HTTPException) as error:
        review.edit_working_draft('1234567890abcdef',
            review.LocalEditRequest(body='WRONG', expected_revision=2),
            SimpleNamespace(), 'owner-a')
    assert error.value.status_code == 409
    assert local_drafts.load('owner-a', '1234567890abcdef')['body'] == 'LOCAL'
