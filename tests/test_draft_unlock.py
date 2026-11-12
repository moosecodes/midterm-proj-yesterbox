"""A failed Gmail draft write must not lock a conversation forever.

Definite refusals release the reservation; unknown outcomes stay blocked until
the owner re-checks Gmail through /drafts/resolve. No network required.
"""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from googleapiclient.errors import HttpError

from api import draft_ledger
from api import draft_review as dr

MESSAGE = "18abcdef0123456"
THREAD = "thread1"
USER = "user1"


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("YESTERBOX_DRAFT_LEDGER_DB", str(tmp_path / "draft_ledger.sqlite3"))
    monkeypatch.setenv("YESTERBOX_ACCOUNTS_DB", str(tmp_path / "accounts.sqlite3"))
    monkeypatch.setattr(dr, "require_csrf", lambda request: None)
    monkeypatch.setattr(dr, "_reply_context", lambda service, message_id: {
        "message_id": MESSAGE, "thread_id": THREAD, "to": "someone@example.org",
        "account": "me@example.org", "subject": "Question",
        "rfc_id": "<original@example.org>", "references": "", "body": "Hello",
    })


def _http_error(status):
    return HttpError(SimpleNamespace(status=status, reason="x"), b'{"error": "private detail"}')


class Operation:
    def __init__(self, outcome):
        self.outcome = outcome

    def execute(self, **kwargs):
        assert kwargs.get("num_retries", 0) in (0, 2)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class Gmail:
    """Minimal Gmail fake: drafts in THREAD plus a scripted create outcome."""

    def __init__(self, *, create=None, drafts=()):
        self.create_outcome = create if create is not None else {"id": "draft-new"}
        self.draft_ids = list(drafts)
        self.created = 0

    def users(self): return self
    def drafts(self): return self

    def create(self, **kwargs):
        self.created += 1
        return Operation(self.create_outcome)

    def list(self, **kwargs):
        return Operation({"drafts": [
            {"id": ident, "message": {"threadId": THREAD}} for ident in self.draft_ids
        ] + [{"id": "elsewhere", "message": {"threadId": "other-thread"}}]})


def _save(monkeypatch, gmail):
    monkeypatch.setattr(dr, "user_gmail_service", lambda user: gmail)
    request = dr.SaveRequest(message_id=MESSAGE, body="Approved", approved=True)
    return dr.save_draft(request, SimpleNamespace(), USER)


def _resolve(monkeypatch, gmail, **overrides):
    monkeypatch.setattr(dr, "user_gmail_service", lambda user: gmail)
    payload = dr.ResolveRequest(**{"thread_id": THREAD, "checked_gmail": True, **overrides})
    return dr.resolve_blocked_draft(payload, SimpleNamespace(), USER)


@pytest.mark.parametrize("status", sorted(dr._DEFINITE_REJECTIONS))
def test_definite_refusal_releases_the_conversation(monkeypatch, status):
    with pytest.raises(HTTPException) as err:
        _save(monkeypatch, Gmail(create=_http_error(status)))
    assert err.value.status_code == 502
    assert "rejected" in err.value.detail and "private detail" not in err.value.detail
    assert draft_ledger.get(USER, THREAD) is None
    # The same message can be saved once the cause is fixed.
    assert _save(monkeypatch, Gmail())["saved"] is True
    assert draft_ledger.get(USER, THREAD)["status"] == "saved"


@pytest.mark.parametrize("failure", [_http_error(500), _http_error(503), TimeoutError("lost")])
def test_unknown_outcome_still_blocks(monkeypatch, failure):
    with pytest.raises(HTTPException) as err:
        _save(monkeypatch, Gmail(create=failure))
    assert err.value.status_code == 502
    assert draft_ledger.get(USER, THREAD)["status"] == "uncertain"
    retry = Gmail()
    with pytest.raises(HTTPException) as err:
        _save(monkeypatch, retry)
    assert err.value.status_code == 409 and retry.created == 0


def _block(monkeypatch):
    with pytest.raises(HTTPException):
        _save(monkeypatch, Gmail(create=TimeoutError("lost")))


def test_resolve_with_no_gmail_draft_allows_a_new_save(monkeypatch):
    _block(monkeypatch)
    result = _resolve(monkeypatch, Gmail(drafts=()))
    assert result == {"thread_id": THREAD, "resolution": "released", "draft_id": None, "sent": False}
    assert draft_ledger.get(USER, THREAD) is None
    assert _save(monkeypatch, Gmail())["saved"] is True


def test_resolve_adopts_the_single_gmail_draft(monkeypatch):
    _block(monkeypatch)
    result = _resolve(monkeypatch, Gmail(drafts=("draft-found",)))
    assert result["resolution"] == "adopted" and result["draft_id"] == "draft-found"
    record = draft_ledger.get(USER, THREAD)
    assert record["status"] == "saved" and record["draft_id"] == "draft-found"
    assert record["message_id"] == MESSAGE


def test_resolve_refuses_when_several_drafts_exist(monkeypatch):
    _block(monkeypatch)
    with pytest.raises(HTTPException) as err:
        _resolve(monkeypatch, Gmail(drafts=("a", "b")))
    assert err.value.status_code == 409
    assert draft_ledger.get(USER, THREAD)["status"] == "uncertain"


def test_resolve_requires_confirmation_and_a_blocked_record(monkeypatch):
    with pytest.raises(HTTPException) as err:
        _resolve(monkeypatch, Gmail())
    assert err.value.status_code == 404
    _block(monkeypatch)
    with pytest.raises(HTTPException) as err:
        _resolve(monkeypatch, Gmail(), checked_gmail=False)
    assert err.value.status_code == 400
    assert draft_ledger.get(USER, THREAD)["status"] == "uncertain"
    _resolve(monkeypatch, Gmail(drafts=("d1",)))
    with pytest.raises(HTTPException) as err:
        _resolve(monkeypatch, Gmail(drafts=("d1",)))
    assert err.value.status_code == 409  # already saved: nothing to unlock


def test_resolve_is_scoped_to_the_owner(monkeypatch):
    _block(monkeypatch)
    monkeypatch.setattr(dr, "user_gmail_service", lambda user: Gmail())
    with pytest.raises(HTTPException) as err:
        dr.resolve_blocked_draft(dr.ResolveRequest(thread_id=THREAD, checked_gmail=True),
                                 SimpleNamespace(), "someone-else")
    assert err.value.status_code == 404
    assert draft_ledger.get(USER, THREAD)["status"] == "uncertain"


def test_fresh_pending_write_is_not_resolved_but_abandoned_one_is():
    draft_ledger.reserve(USER, THREAD, MESSAGE)
    assert draft_ledger.resolve_blocked(USER, THREAD, None) is None
    assert draft_ledger.get(USER, THREAD)["status"] == "pending"
    import time
    later = time.time() + draft_ledger.STALE_PENDING_SECONDS + 1
    assert draft_ledger.resolve_blocked(USER, THREAD, None, now=later) == "released"
    assert draft_ledger.get(USER, THREAD) is None


def test_release_never_removes_a_saved_or_uncertain_record():
    op = draft_ledger.reserve(USER, THREAD, MESSAGE)
    draft_ledger.mark_uncertain(USER, THREAD, op)
    assert draft_ledger.release(USER, THREAD, op) is False
    assert draft_ledger.get(USER, THREAD)["status"] == "uncertain"


def test_thread_id_is_validated():
    with pytest.raises(ValueError):
        dr.ResolveRequest(thread_id="bad id; drop", checked_gmail=True)
