"""Offline unit tests for Step 10D. No Gmail/OpenAI network calls."""
import base64
from email import policy
from email.parser import BytesParser
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from api import draft_review as dr


class Operation:
    def __init__(self, data):
        self.data = data
    def execute(self, **_kwargs):
        return self.data


class Gmail:
    def __init__(self):
        self.saved = []
        self.drafts_data = []
        self.original = {
            "id": "18abcdef0123456", "threadId": "thread1", "labelIds": ["INBOX"],
            "payload": {"headers": [
                {"name": "From", "value": "Someone <someone@example.org>"},
                {"name": "To", "value": "me@example.org"},
                {"name": "Subject", "value": "Meeting request"},
                {"name": "Message-ID", "value": "<abc@example.org>"},
            ]},
        }
    def users(self): return self
    def messages(self): return self
    def threads(self): return self
    def drafts(self): return self
    def get(self, **kwargs):
        if kwargs.get("format") == "full": return Operation(self.original)
        return Operation({"messages": [{"id": "18abcdef0123456", "internalDate": "10"}]})
    def getProfile(self, **_kwargs): return Operation({"emailAddress": "me@example.org"})
    def list(self, **_kwargs): return Operation({"drafts": self.drafts_data})
    def create(self, **kwargs):
        self.saved.append(kwargs["body"])
        return Operation({"id": "draft1"})


def test_only_explicitly_approved_save(monkeypatch):
    gmail = Gmail()
    monkeypatch.setattr(dr, "require_csrf", lambda request: None)
    monkeypatch.setattr(dr, "user_gmail_service", lambda user: gmail)
    with pytest.raises(HTTPException) as exc:
        dr.save_draft(dr.SaveRequest(message_id="18abcdef0123456", body="Thank you", approved=False), SimpleNamespace(), "user1")
    assert exc.value.status_code == 400
    assert gmail.saved == []
    result = dr.save_draft(dr.SaveRequest(message_id="18abcdef0123456", body="Thank you", approved=True), SimpleNamespace(), "user1")
    assert result["saved"] is True and result["sent"] is False
    assert len(gmail.saved) == 1
    email = BytesParser(policy=policy.default).parsebytes(
        base64.urlsafe_b64decode(gmail.saved[0]["message"]["raw"])
    )
    assert email["To"] == "someone@example.org"
    assert email["In-Reply-To"] == "<abc@example.org>"
    assert email.get_content().strip() == "Thank you"


def test_existing_thread_draft_blocked(monkeypatch):
    gmail = Gmail()
    gmail.drafts_data = [{"message": {"threadId": "thread1"}}]
    monkeypatch.setattr(dr, "require_csrf", lambda request: None)
    monkeypatch.setattr(dr, "user_gmail_service", lambda user: gmail)
    with pytest.raises(HTTPException) as exc:
        dr.save_draft(dr.SaveRequest(message_id="18abcdef0123456", body="Thank you", approved=True), SimpleNamespace(), "user2")
    assert exc.value.status_code == 409
    assert gmail.saved == []


def test_rejects_reply_to_self(monkeypatch):
    gmail = Gmail()
    gmail.original["payload"]["headers"][0]["value"] = "me@example.org"
    with pytest.raises(HTTPException) as exc:
        dr._reply_context(gmail, "18abcdef0123456")
    assert exc.value.status_code == 409


def test_rejects_invalid_message_id():
    with pytest.raises(HTTPException) as exc:
        dr._reply_context(Gmail(), "../escape")
    assert exc.value.status_code == 404


def test_reply_subject():
    assert dr._reply_subject("Re: Existing") == "Re: Existing"
    assert dr._reply_subject("Question") == "Re: Question"
