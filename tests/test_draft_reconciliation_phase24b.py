"""Offline read-only Gmail draft reconciliation tests. No network calls."""
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from api import draft_review as dr
from api import draft_ledger as ledger


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("YESTERBOX_DRAFT_LEDGER_DB", str(tmp_path / "ledger.sqlite3"))
    monkeypatch.setenv("YESTERBOX_ACCOUNTS_DB", str(tmp_path / "accounts.sqlite3"))


class Operation:
    def __init__(self, value): self.value = value
    def execute(self, **kwargs): return self.value


class Gmail:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []
    def users(self): return self
    def drafts(self): return self
    def list(self, **kwargs):
        self.calls.append(kwargs)
        return Operation(self.pages[kwargs.get("pageToken", "start")])
    def create(self, **kwargs):
        raise AssertionError("Reconciliation must never create drafts")


def reserve_uncertain(user="user-1", thread="thread-1"):
    token = ledger.reserve(user, thread, "message-1")
    ledger.mark_uncertain(user, thread, token)


def test_match_is_candidate_and_lock_stays(monkeypatch):
    reserve_uncertain()
    gmail = Gmail({"start": {"drafts": [{"id": "d-1", "message": {"threadId": "other"}}], "nextPageToken": "next"},
                   "next": {"drafts": [{"id": "d-2", "message": {"threadId": "thread-1"}}]}})
    monkeypatch.setattr(dr, "user_gmail_service", lambda user: gmail)
    result = dr.reconcile_draft("thread-1", "user-1")
    assert result["matching_draft_ids"] == ["d-2"]
    assert result["classification"] == "possible_match"
    assert result["manual_review_required"] and result["approval_lock_preserved"]
    assert ledger.get("user-1", "thread-1")["status"] == "uncertain"
    assert ledger.reserve("user-1", "thread-1", "message-1") is None
    assert len(gmail.calls) == 2


def test_no_match_does_not_unlock(monkeypatch):
    reserve_uncertain()
    monkeypatch.setattr(dr, "user_gmail_service", lambda user: Gmail({"start": {"drafts": []}}))
    result = dr.reconcile_draft("thread-1", "user-1")
    assert result["classification"] == "not_found_in_current_drafts"
    assert result["matching_draft_ids"] == []
    assert ledger.get("user-1", "thread-1")["status"] == "uncertain"


def test_account_isolation_before_gmail_call(monkeypatch):
    reserve_uncertain("user-1")
    monkeypatch.setattr(dr, "user_gmail_service", lambda user: (_ for _ in ()).throw(AssertionError("Must not access Gmail")))
    with pytest.raises(HTTPException) as err:
        dr.reconcile_draft("thread-1", "user-2")
    assert err.value.status_code == 404


def test_incomplete_pagination_fails_closed(monkeypatch):
    reserve_uncertain()
    monkeypatch.setattr(dr, "user_gmail_service", lambda user: Gmail({"start": {"drafts": [], "nextPageToken": "next"}, "next": {"drafts": [], "nextPageToken": "next"}}))
    with pytest.raises(HTTPException) as err:
        dr.reconcile_draft("thread-1", "user-1")
    assert err.value.status_code == 503
    assert ledger.get("user-1", "thread-1")["status"] == "uncertain"


def test_invalid_thread_id(monkeypatch):
    with pytest.raises(HTTPException) as err:
        dr.reconcile_draft("../bad", "user-1")
    assert err.value.status_code == 422
