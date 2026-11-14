"""An approved Gmail draft is updated in place, never duplicated or sent."""
from types import SimpleNamespace
import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from api import draft_review as dr


class Operation:
    def __init__(self, result): self.result = result
    def execute(self, **kw):
        if kw.get('num_retries', 0) != 0 and self.result.get('kind') == 'update':
            raise AssertionError('Gmail write cannot be retried')
        return self.result


class Gmail:
    def __init__(self):
        self.created = 0; self.updated = 0; self.fail_update = False
    def users(self): return self
    def messages(self): return self
    def threads(self): return self
    def drafts(self): return self
    def getProfile(self, **kw): return Operation({'emailAddress':'me@example.org'})
    def get(self, **kw):
        if kw.get('id') == 'draft-1':
            return Operation({'id':'draft-1','message':{'threadId':'thread-1'}})
        if kw.get('format') == 'full':
            return Operation({'id':'1234567890abcdef', 'threadId':'thread-1', 'labelIds':['INBOX'],
                'payload':{'headers':[
                    {'name':'From','value':'someone@example.org'},
                    {'name':'To','value':'me@example.org'},
                    {'name':'Subject','value':'Meeting'},
                    {'name':'Message-ID','value':'<x@example.org>'},
                ]}})
        return Operation({'messages':[{'id':'1234567890abcdef','internalDate':'30'}]})
    def list(self, **kw):
        return Operation({'drafts':[{'id':'draft-1','message':{'threadId':'thread-1'}}]})
    def create(self, **kw):
        self.created += 1
        raise AssertionError('Never create second draft')
    def update(self, **kw):
        self.updated += 1
        assert kw['id'] == 'draft-1'
        if self.fail_update:
            return FailingOperation()
        return Operation({'id':'draft-1'})


class FailingOperation:
    def execute(self, **kw):
        assert kw['num_retries'] == 0
        raise OSError('Gmail update outcome unknown')


@pytest.fixture(autouse=True)
def setup(monkeypatch, tmp_path):
    monkeypatch.setenv('YESTERBOX_DRAFT_LEDGER_DB',str(tmp_path / 'ledger.db'))
    monkeypatch.setenv('YESTERBOX_ACCOUNTS_DB',str(tmp_path / 'accounts.sqlite3'))
    monkeypatch.setenv('YESTERBOX_TOKEN_ENCRYPTION_KEY',Fernet.generate_key().decode())
    monkeypatch.setattr(dr, 'require_csrf', lambda request: None)


def seed():
    op = dr.draft_ledger.reserve('u1','thread-1','1234567890abcdef')
    dr.draft_ledger.mark_saved('u1','thread-1',op,'draft-1')
    return dr.local_drafts.replace_generated('u1','1234567890abcdef','someone@example.org','Re: Meeting','REPLY')


def test_existing_draft_is_updated_without_creating(monkeypatch):
    gmail=Gmail(); monkeypatch.setattr(dr, 'user_gmail_service', lambda user: gmail)
    revision=seed()
    result=dr.update_saved_draft(dr.SaveRequest(
        message_id='1234567890abcdef',body='REPLY',approved=True,revision=revision),
        SimpleNamespace(), 'u1')
    assert result['saved'] is True and result['updated'] is True and result['sent'] is False
    assert gmail.updated == 1 and gmail.created == 0
    assert dr.draft_ledger.get('u1','thread-1')['status'] == 'saved'
    assert dr.local_drafts.load('u1','1234567890abcdef')['synced'] is True
    assert dr.local_drafts.replace_generated('u1','1234567890abcdef','someone@example.org','Re: Meeting','NEXT') == 2
    result=dr.update_saved_draft(dr.SaveRequest(
        message_id='1234567890abcdef',body='NEXT',approved=True,revision=2), SimpleNamespace(),'u1')
    assert result['updated'] is True and gmail.updated == 2 and gmail.created == 0


def test_update_failure_locks_approval(monkeypatch):
    gmail=Gmail(); gmail.fail_update=True
    monkeypatch.setattr(dr,'user_gmail_service',lambda user: gmail)
    revision=seed()
    request=dr.SaveRequest(message_id='1234567890abcdef',body='REPLY',approved=True,revision=revision)
    with pytest.raises(HTTPException) as error:
        dr.update_saved_draft(request,SimpleNamespace(),'u1')
    assert error.value.status_code == 502
    assert dr.draft_ledger.get('u1','thread-1')['status'] == 'uncertain'
    with pytest.raises(HTTPException) as error:
        dr.update_saved_draft(request,SimpleNamespace(),'u1')
    assert error.value.status_code == 409
    assert gmail.updated == 1 and gmail.created == 0


def test_stale_revision_blocks_gmail_write(monkeypatch):
    gmail=Gmail(); monkeypatch.setattr(dr,'user_gmail_service',lambda user: gmail)
    seed()
    dr.local_drafts.update_body('u1','1234567890abcdef','NEW',1)
    with pytest.raises(HTTPException) as error:
        dr.update_saved_draft(dr.SaveRequest(
            message_id='1234567890abcdef',body='REPLY',approved=True,revision=1),
            SimpleNamespace(),'u1')
    assert error.value.status_code == 409
    assert gmail.updated == 0


class RejectedOperation:
    def execute(self, **kw):
        from googleapiclient.errors import HttpError
        assert kw['num_retries'] == 0
        raise HttpError(SimpleNamespace(status=403, reason='Forbidden'), b'{"error": "private"}')


def test_definitely_rejected_update_keeps_existing_draft_record(monkeypatch):
    gmail=Gmail()
    monkeypatch.setattr(gmail, 'update', lambda **kw: RejectedOperation())
    monkeypatch.setattr(dr,'user_gmail_service',lambda user: gmail)
    revision=seed()
    request=dr.SaveRequest(message_id='1234567890abcdef',body='REPLY',approved=True,revision=revision)
    with pytest.raises(HTTPException) as error:
        dr.update_saved_draft(request,SimpleNamespace(),'u1')
    assert error.value.status_code == 502
    assert 'unchanged' in error.value.detail and 'private' not in error.value.detail
    # Gmail refused outright, so the existing draft is intact and not locked.
    record = dr.draft_ledger.get('u1','thread-1')
    assert record['status'] == 'saved' and record['draft_id'] == 'draft-1'
