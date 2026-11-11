"""Offline regression tests for non-idempotent Gmail draft creation."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from api import draft_review as dr


@pytest.fixture(autouse=True)
def isolate_ledger(monkeypatch, tmp_path):
    monkeypatch.setenv("YESTERBOX_DRAFT_LEDGER_DB", str(tmp_path / "draft_ledger.sqlite3"))
    monkeypatch.setenv("YESTERBOX_ACCOUNTS_DB", str(tmp_path / "accounts.sqlite3"))


def _context():
    return {
        "message_id": "18abcdef0123456", "thread_id": "thread1",
        "to": "someone@example.org", "account": "me@example.org",
        "subject": "Question", "rfc_id": "<original@example.org>",
        "references": "", "body": "Hello",
    }


class WriteOperation:
    def __init__(self, *, lost_response=False):
        self.calls = []
        self.lost_response = lost_response

    def execute(self, **kwargs):
        self.calls.append(kwargs)
        if self.lost_response:
            # Simulate Gmail accepting a write, but the response disappearing.
            raise TimeoutError("private draft body: should never be logged")
        return {"id": "draft-id-1"}


class FakeGmail:
    def __init__(self, operation):
        self.operation = operation
        self.create_calls = 0

    def users(self): return self
    def drafts(self): return self

    def create(self, **kwargs):
        self.create_calls += 1
        assert kwargs["userId"] == "me"
        assert kwargs["body"]["message"]["threadId"] == "thread1"
        return self.operation


@pytest.mark.parametrize("lost_response", [False, True])
def test_gmail_create_is_attempted_once_without_sdk_retries(monkeypatch, lost_response):
    op = WriteOperation(lost_response=lost_response)
    gmail = FakeGmail(op)
    monkeypatch.setattr(dr, "require_csrf", lambda request: None)
    monkeypatch.setattr(dr, "user_gmail_service", lambda user: gmail)
    monkeypatch.setattr(dr, "_reply_context", lambda service, message_id: _context())
    monkeypatch.setattr(dr, "_no_draft_in_thread", lambda service, thread_id: None)
    request = dr.SaveRequest(message_id="18abcdef0123456", body="Approved", approved=True)

    if lost_response:
        with pytest.raises(HTTPException) as err:
            dr.save_draft(request, SimpleNamespace(), "user1")
        assert err.value.status_code == 502
        assert "private draft body" not in err.value.detail
        assert dr.draft_ledger.get("user1", "thread1")["status"] == "uncertain"
    else:
        result = dr.save_draft(request, SimpleNamespace(), "user1")
        assert result["sent"] is False
        assert dr.draft_ledger.get("user1", "thread1")["status"] == "saved"

    assert gmail.create_calls == 1
    assert op.calls == [{"num_retries": 0}]

    # Even on an ambiguous outcome, a second save is rejected before Gmail.
    with pytest.raises(HTTPException) as err:
        dr.save_draft(request, SimpleNamespace(), "user1")
    assert err.value.status_code == 409
    assert gmail.create_calls == 1


def test_create_helper_does_not_turn_write_error_into_message_not_found():
    op = WriteOperation(lost_response=True)
    with pytest.raises(HTTPException) as err:
        dr._create_draft_without_retry(op)
    assert err.value.status_code == 502
    assert op.calls == [{"num_retries": 0}]
