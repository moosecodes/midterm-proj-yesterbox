"""Offline unit tests for Step 10D. No Gmail/OpenAI network calls."""
import base64
from email import policy
from email.parser import BytesParser
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from cryptography.fernet import Fernet
from api import draft_review as dr


@pytest.fixture(autouse=True)
def isolated_draft_ledger(monkeypatch, tmp_path):
    # Do not let offline mocked Gmail calls write to the real app approval DB.
    monkeypatch.setenv("YESTERBOX_DRAFT_LEDGER_DB", str(tmp_path / "test_draft_ledger.sqlite3"))
    monkeypatch.setenv("YESTERBOX_ACCOUNTS_DB", str(tmp_path / "accounts.sqlite3"))
    monkeypatch.setenv("YESTERBOX_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())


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
    email = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(gmail.saved[0]["message"]["raw"]))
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


def test_duplicate_save_blocked_across_calls(monkeypatch):
    gmail = Gmail()
    monkeypatch.setattr(dr, "require_csrf", lambda request: None)
    monkeypatch.setattr(dr, "user_gmail_service", lambda user: gmail)
    req = dr.SaveRequest(message_id="18abcdef0123456", body="Reply", approved=True)
    assert dr.save_draft(req, SimpleNamespace(), "user1")["saved"]
    with pytest.raises(HTTPException) as exc:
        dr.save_draft(req, SimpleNamespace(), "user1")
    assert exc.value.status_code == 409
    assert len(gmail.saved) == 1


def test_gmail_failure_blocks_retry(monkeypatch):
    gmail = Gmail()
    monkeypatch.setattr(dr, "require_csrf", lambda request: None)
    monkeypatch.setattr(dr, "user_gmail_service", lambda user: gmail)
    def fail(*args, **kwargs):
        raise OSError("Connection broke after write may have succeeded")
    monkeypatch.setattr(gmail, "create", fail)
    req = dr.SaveRequest(message_id="18abcdef0123456", body="Reply", approved=True)
    with pytest.raises(HTTPException) as exc:
        dr.save_draft(req, SimpleNamespace(), "user1")
    assert exc.value.status_code == 502
    assert dr.draft_ledger.get("user1", "thread1")["status"] == "uncertain"
    with pytest.raises(HTTPException) as exc:
        dr.save_draft(req, SimpleNamespace(), "user1")
    assert exc.value.status_code == 409


def test_preview_uses_context_aware_pipeline_without_saving(monkeypatch):
    """Preview extracts, composes, and returns text without Gmail writes."""
    from api import reply_composer, reply_request_extractor, usage
    from api.reply_planning import ReplyPlan

    gmail = Gmail()
    calls = []

    monkeypatch.setattr(dr, "require_csrf", lambda request: None)
    monkeypatch.setattr(dr, "_throttle_preview", lambda user: None)
    monkeypatch.setattr(dr, "user_gmail_service", lambda user: gmail)
    monkeypatch.setattr(
        dr, "_body_text_with_status",
        lambda payload: ("Hi, just confirming I received your proposal.", False),
    )

    def fake_extract(email_text):
        assert usage._SCOPE.get() is not None
        assert "Subject: Meeting request\n" in email_text
        assert "Original email:\n" in email_text
        assert "received your proposal" in email_text

        calls.append("extract")
        return ReplyPlan(requests=[])

    def fake_compose(email_text, plan):
        assert usage._SCOPE.get() is not None
        assert plan.requests == []

        calls.append("compose")
        return "Thanks for letting me know!"

    monkeypatch.setattr(
        reply_request_extractor,
        "extract_reply_requests",
        fake_extract,
    )
    monkeypatch.setattr(
        reply_composer,
        "compose_structured_reply",
        fake_compose,
    )

    result = dr.preview_draft(
        dr.PreviewRequest(message_id="18abcdef0123456"),
        SimpleNamespace(),
        "user-preview",
    )

    assert calls == ["extract", "compose"]
    assert result["body"] == "Thanks for letting me know!"
    assert result["subject"] == "Re: Meeting request"
    assert result["saved"] is False

    # Preview must never create a Gmail draft.
    assert gmail.saved == []


def test_preview_quality_failure_returns_safe_error(monkeypatch):
    """Rejected AI output must not be returned or saved to Gmail."""
    from api import reply_composer, reply_request_extractor
    from api.reply_planning import ReplyPlan

    gmail = Gmail()
    rejected_text = "I'll get back to you with my rate. Best,\n[YOUR NAME]"

    monkeypatch.setattr(dr, "require_csrf", lambda request: None)
    monkeypatch.setattr(dr, "_throttle_preview", lambda user: None)
    monkeypatch.setattr(dr, "user_gmail_service", lambda user: gmail)
    monkeypatch.setattr(
        dr, "_body_text_with_status",
        lambda payload: ("What is your hourly rate?", False),
    )

    plan = ReplyPlan.model_validate({
        "requests": [{
            "request": "What is your hourly rate?",
            "kind": "question",
            "status": "needs_owner_input",
            "owner_input_needed": "Provide hourly rate",
        }]
    })

    monkeypatch.setattr(
        reply_request_extractor,
        "extract_reply_requests",
        lambda email_text: plan,
    )
    monkeypatch.setattr(
        reply_composer,
        "compose_structured_reply",
        lambda *_: (_ for _ in ()).throw(
            ValueError("SEMANTIC_MISMATCH: Rejected reply")
        ),
    )

    with pytest.raises(HTTPException) as exc:
        dr.preview_draft(
            dr.PreviewRequest(message_id="18abcdef0123456"),
            SimpleNamespace(),
            "user-quality-failure",
        )

    assert exc.value.status_code == 502
    assert exc.value.detail == "Unable to generate reply preview"
    assert rejected_text not in str(exc.value.detail)
    assert gmail.saved == []


@pytest.mark.parametrize(
    ("error_name", "expected_status", "expected_detail"),
    [
        ("BudgetExceeded", 429, "AI spending limit reached"),
        (
            "BudgetConfigurationError",
            503,
            "AI spending limits unavailable",
        ),
    ],
)
def test_preview_budget_failures_are_safe(
    monkeypatch,
    error_name,
    expected_status,
    expected_detail,
):
    """AI budget failures must not compose, save, or leak internals."""
    from api import reply_composer, reply_request_extractor
    from api import quota

    gmail = Gmail()
    composer_calls = []

    monkeypatch.setattr(dr, "require_csrf", lambda request: None)
    monkeypatch.setattr(dr, "_throttle_preview", lambda user: None)
    monkeypatch.setattr(dr, "user_gmail_service", lambda user: gmail)
    monkeypatch.setattr(
        dr,
        "_body_text_with_status",
        lambda payload: ("What is your hourly rate?", False),
    )

    error_type = getattr(quota, error_name)

    def fail_extraction(email_text):
        raise error_type("Sensitive internal budget details")

    def unexpected_composition(email_text, plan):
        composer_calls.append(True)
        raise AssertionError("Composer must not run")

    monkeypatch.setattr(
        reply_request_extractor,
        "extract_reply_requests",
        fail_extraction,
    )
    monkeypatch.setattr(
        reply_composer,
        "compose_structured_reply",
        unexpected_composition,
    )

    with pytest.raises(HTTPException) as exc:
        dr.preview_draft(
            dr.PreviewRequest(message_id="18abcdef0123456"),
            SimpleNamespace(),
            f"user-budget-{error_name}",
        )

    assert exc.value.status_code == expected_status
    assert exc.value.detail == expected_detail
    assert "Sensitive internal" not in str(exc.value.detail)
    assert composer_calls == []
    assert gmail.saved == []


@pytest.mark.parametrize(
    ("error_name", "expected_status"),
    [
        ("BudgetExceeded", 429),
        ("BudgetConfigurationError", 503),
    ],
)
def test_preview_composer_budget_failure(
    monkeypatch,
    error_name,
    expected_status,
):
    """Second AI call must preserve budget handling and never save."""
    from api import quota, reply_composer, reply_request_extractor, usage
    from api.reply_planning import ReplyPlan

    gmail = Gmail()
    calls = []
    user_id = f"user-composer-budget-{error_name}"

    monkeypatch.setattr(dr, "require_csrf", lambda request: None)
    monkeypatch.setattr(dr, "_throttle_preview", lambda user: None)
    monkeypatch.setattr(dr, "user_gmail_service", lambda user: gmail)
    monkeypatch.setattr(
        dr,
        "_body_text_with_status",
        lambda payload: ("What is your hourly rate?", False),
    )

    def fake_extract(email_text):
        scope = usage._SCOPE.get()
        assert scope is not None
        calls.append(("extract", scope))
        return ReplyPlan(requests=[])

    def fail_compose(email_text, plan):
        scope = usage._SCOPE.get()
        assert scope is not None
        calls.append(("compose", scope))
        raise getattr(quota, error_name)(
            "Sensitive internal budget details"
        )

    monkeypatch.setattr(
        reply_request_extractor,
        "extract_reply_requests",
        fake_extract,
    )
    monkeypatch.setattr(
        reply_composer,
        "compose_structured_reply",
        fail_compose,
    )

    with pytest.raises(HTTPException) as exc:
        dr.preview_draft(
            dr.PreviewRequest(message_id="18abcdef0123456"),
            SimpleNamespace(),
            user_id,
        )

    assert exc.value.status_code == expected_status
    assert "Sensitive internal" not in str(exc.value.detail)

    # Extraction and composition execute in the same usage scope.
    assert [name for name, _ in calls] == ["extract", "compose"]
    assert calls[0][1] == calls[1][1]

    assert gmail.saved == []


@pytest.mark.parametrize("approval_status", ["pending", "uncertain", "saved"])
def test_preview_regeneration_allowed_with_prior_approval_but_save_still_blocked(
    monkeypatch, approval_status
):
    """Read-only previews never consume/clear a durable save reservation."""
    from api import reply_composer, reply_request_extractor
    from api.reply_planning import ReplyPlan

    gmail = Gmail()
    monkeypatch.setattr(dr, "require_csrf", lambda request: None)
    monkeypatch.setattr(dr, "_throttle_preview", lambda user: None)
    monkeypatch.setattr(dr, "user_gmail_service", lambda user: gmail)
    monkeypatch.setattr(dr, "_body_text_with_status", lambda payload: ("Please confirm receipt.", False))
    monkeypatch.setattr(
        reply_request_extractor, "extract_reply_requests",
        lambda _email_text: ReplyPlan(requests=[]),
    )
    calls = []

    def compose(_email_text, _plan):
        calls.append(True)
        return f"Fresh preview {len(calls)}"

    monkeypatch.setattr(reply_composer, "compose_structured_reply", compose)
    user_id = f"preview-{approval_status}"
    operation = dr.draft_ledger.reserve(user_id, "thread1", "18abcdef0123456")
    if approval_status == "saved":
        dr.draft_ledger.mark_saved(user_id, "thread1", operation, "draft-previous")
    elif approval_status == "uncertain":
        dr.draft_ledger.mark_uncertain(user_id, "thread1", operation)

    before = dr.draft_ledger.approvals_in_thread(user_id, "thread1")
    first = dr.preview_draft(dr.PreviewRequest(message_id="18abcdef0123456"), SimpleNamespace(), user_id)
    second = dr.preview_draft(dr.PreviewRequest(message_id="18abcdef0123456"), SimpleNamespace(), user_id)
    assert [first["body"], second["body"]] == ["Fresh preview 1", "Fresh preview 2"]
    assert first["saved"] is False and second["saved"] is False
    assert gmail.saved == []
    assert dr.draft_ledger.approvals_in_thread(user_id, "thread1") == before

    # Even after repeated previews, approval reservations must still prevent
    # duplicate Gmail drafts (including pending or uncertain save outcomes).
    with pytest.raises(HTTPException) as exc:
        dr.save_draft(
            dr.SaveRequest(message_id="18abcdef0123456", body=second["body"], approved=True),
            SimpleNamespace(), user_id,
        )
    assert exc.value.status_code == 409
    assert gmail.saved == []


def test_preview_regeneration_with_existing_gmail_draft_does_not_allow_duplicate_save(monkeypatch):
    """An existing Gmail draft is a save-time conflict, not a preview conflict."""
    from api import reply_composer, reply_request_extractor
    from api.reply_planning import ReplyPlan

    gmail = Gmail()
    gmail.drafts_data = [{"id": "draft-existing", "message": {"threadId": "thread1"}}]
    monkeypatch.setattr(dr, "require_csrf", lambda request: None)
    monkeypatch.setattr(dr, "_throttle_preview", lambda user: None)
    monkeypatch.setattr(dr, "user_gmail_service", lambda user: gmail)
    monkeypatch.setattr(dr, "_body_text_with_status", lambda payload: ("Please reply.", False))
    monkeypatch.setattr(
        reply_request_extractor, "extract_reply_requests",
        lambda _email_text: ReplyPlan(requests=[]),
    )
    monkeypatch.setattr(
        reply_composer, "compose_structured_reply",
        lambda _email_text, _plan: "New read-only AI suggestion",
    )

    user_id = "preview-with-gmail-draft"
    result = dr.preview_draft(dr.PreviewRequest(message_id="18abcdef0123456"), SimpleNamespace(), user_id)
    assert result["body"] == "New read-only AI suggestion"
    assert result["saved"] is False
    assert dr.draft_ledger.approvals_in_thread(user_id, "thread1") == []
    with pytest.raises(HTTPException) as exc:
        dr.save_draft(
            dr.SaveRequest(message_id="18abcdef0123456", body=result["body"], approved=True),
            SimpleNamespace(), user_id,
        )
    assert exc.value.status_code == 409
    assert gmail.saved == []

class GmailWithThreadHistory(Gmail):
    """Simulate the metadata returned by Gmail threads.get()."""

    def __init__(self, thread_messages):
        super().__init__()
        self.thread_messages = thread_messages

    def get(self, **kwargs):
        if kwargs.get("format") == "metadata":
            return Operation({"messages": self.thread_messages})
        return super().get(**kwargs)


def test_newer_gmail_draft_does_not_block_regeneration_or_allow_duplicate_save(monkeypatch):
    """A saved draft is newer in the thread, but is not a received reply."""
    from api import reply_composer, reply_request_extractor
    from api.reply_planning import ReplyPlan

    gmail = GmailWithThreadHistory([
        {"id": "18abcdef0123456", "internalDate": "100", "labelIds": ["INBOX"]},
        {"id": "18abcdef0123499", "internalDate": "200", "labelIds": ["DRAFT"]},
    ])
    gmail.drafts_data = [{"id": "draft-1", "message": {"threadId": "thread1"}}]
    monkeypatch.setattr(dr, "require_csrf", lambda _request: None)
    monkeypatch.setattr(dr, "_throttle_preview", lambda _user: None)
    monkeypatch.setattr(dr, "user_gmail_service", lambda _user: gmail)
    monkeypatch.setattr(dr, "_body_text_with_status", lambda _payload: ("Please confirm receipt.", False))
    monkeypatch.setattr(
        reply_request_extractor, "extract_reply_requests",
        lambda _text: ReplyPlan(requests=[]),
    )
    preview_count = []

    def compose(_text, _plan):
        preview_count.append(True)
        return f"Unsaved preview {len(preview_count)}"

    monkeypatch.setattr(reply_composer, "compose_structured_reply", compose)

    user_id = "draft-history-user"
    operation = dr.draft_ledger.reserve(user_id, "thread1", "18abcdef0123456")
    dr.draft_ledger.mark_saved(user_id, "thread1", operation, "draft-1")
    before = dr.draft_ledger.get(user_id, "thread1")

    first = dr.preview_draft(
        dr.PreviewRequest(message_id="18abcdef0123456"), SimpleNamespace(), user_id,
    )
    second = dr.preview_draft(
        dr.PreviewRequest(message_id="18abcdef0123456"), SimpleNamespace(), user_id,
    )
    assert (first["body"], second["body"]) == (
        "Unsaved preview 1", "Unsaved preview 2"
    )
    assert not first["saved"] and not second["saved"]
    assert dr.draft_ledger.get(user_id, "thread1") == before
    assert gmail.saved == []

    # The save path must continue to reject attempts to create a second draft.
    with pytest.raises(HTTPException) as exc:
        dr.save_draft(
            dr.SaveRequest(
                message_id="18abcdef0123456", body=second["body"], approved=True
            ),
            SimpleNamespace(), user_id,
        )
    assert exc.value.status_code == 409
    assert gmail.saved == []


@pytest.mark.parametrize("newer_label", ["INBOX", "SENT"])
def test_real_newer_non_draft_message_still_blocks_old_reply(newer_label):
    gmail = GmailWithThreadHistory([
        {"id": "18abcdef0123456", "internalDate": "100", "labelIds": ["INBOX"]},
        {"id": "18abcdef0123499", "internalDate": "200", "labelIds": [newer_label]},
    ])
    with pytest.raises(HTTPException) as exc:
        dr._reply_context(gmail, "18abcdef0123456")
    assert exc.value.status_code == 409
    assert exc.value.detail == "A newer message exists in this conversation"


def test_missing_thread_chronology_fails_closed():
    gmail = GmailWithThreadHistory([
        {"id": "18abcdef0123456", "labelIds": ["INBOX"]},
        {"id": "18abcdef0123499", "internalDate": "200", "labelIds": ["DRAFT"]},
    ])
    with pytest.raises(HTTPException) as exc:
        dr._reply_context(gmail, "18abcdef0123456")
    assert exc.value.status_code == 409
    assert exc.value.detail == "Unable to verify conversation chronology"


def test_only_draft_messages_in_thread_fails_closed():
    gmail = GmailWithThreadHistory([
        {"id": "18abcdef0123499", "internalDate": "200", "labelIds": ["DRAFT"]},
    ])
    with pytest.raises(HTTPException) as exc:
        dr._reply_context(gmail, "18abcdef0123456")
    assert exc.value.status_code == 409
    assert exc.value.detail == "Unable to verify conversation chronology"


def test_long_email_includes_request_beyond_old_eight_thousand_limit(monkeypatch):
    """Do not silently lose a request that appears beyond character 8,000."""
    from api import reply_composer, reply_request_extractor
    from api.reply_planning import ReplyPlan

    gmail = Gmail()
    marker = 'Could you provide the project quote?'
    long_text = 'Context. ' * 1000 + marker
    gmail.original['payload']['mimeType'] = 'text/plain'
    gmail.original['payload']['body'] = {'data': base64.urlsafe_b64encode(long_text.encode()).decode()}

    monkeypatch.setattr(dr, 'require_csrf', lambda _request: None)
    monkeypatch.setattr(dr, '_throttle_preview', lambda _user: None)
    monkeypatch.setattr(dr, 'user_gmail_service', lambda _user: gmail)
    calls = []

    def fake_extract(email_text):
        assert marker in email_text
        assert len(email_text) > 8000
        calls.append('extract')
        return ReplyPlan(requests=[])

    def fake_compose(email_text, _plan):
        assert marker in email_text
        calls.append('compose')
        return 'Regarding the project quote: [ENTER PRICE].'

    monkeypatch.setattr(reply_request_extractor, 'extract_reply_requests', fake_extract)
    monkeypatch.setattr(reply_composer, 'compose_structured_reply', fake_compose)
    result = dr.preview_draft(
        dr.PreviewRequest(message_id='18abcdef0123456'),
        SimpleNamespace(), 'user-long-mail',
    )
    assert calls == ['extract', 'compose']
    assert 'ENTER PRICE' in result['body']
    assert gmail.saved == []


def test_too_long_email_rejects_partial_preview_without_ai_or_gmail(monkeypatch):
    """Unsupported body length fails explicitly, before generation or writes."""
    from api import reply_composer, reply_request_extractor, local_drafts
    from api.message_detail import _MAX_BODY_CHARS

    gmail = Gmail()
    text = 'X' * _MAX_BODY_CHARS + 'Please approve budget.'
    gmail.original['payload']['mimeType'] = 'text/plain'
    gmail.original['payload']['body'] = {'data': base64.urlsafe_b64encode(text.encode()).decode()}

    monkeypatch.setattr(dr, 'require_csrf', lambda _request: None)
    monkeypatch.setattr(dr, '_throttle_preview', lambda _user: None)
    monkeypatch.setattr(dr, 'user_gmail_service', lambda _user: gmail)

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError('AI must not run for a truncated email')

    monkeypatch.setattr(reply_request_extractor, 'extract_reply_requests', fail_if_called)
    monkeypatch.setattr(reply_composer, 'compose_structured_reply', fail_if_called)

    with pytest.raises(HTTPException) as exc:
        dr.preview_draft(
            dr.PreviewRequest(message_id='18abcdef0123456'),
            SimpleNamespace(), 'user-too-long',
        )
    assert exc.value.status_code == 422
    assert 'omitted' in exc.value.detail
    assert gmail.saved == []
    assert local_drafts.load('user-too-long', '18abcdef0123456') is None


@pytest.mark.parametrize("answers, status", [({"R1": "I'm available then."}, "used"), ({}, "permission")])
def test_preview_passes_calendar_answers_to_the_composer(monkeypatch, answers, status):
    from api import reply_availability, reply_composer, reply_request_extractor
    from api.reply_planning import ReplyPlan

    monkeypatch.setattr(dr, "require_csrf", lambda request: None)
    monkeypatch.setattr(dr, "_throttle_preview", lambda user: None)
    monkeypatch.setattr(dr, "user_gmail_service", lambda user: Gmail())
    monkeypatch.setattr(dr, "_body_text_with_status", lambda payload: ("Are you free Thursday?", False))
    monkeypatch.setattr(reply_request_extractor, "extract_reply_requests", lambda text: ReplyPlan(requests=[]))
    seen = {}

    def lookup(user_id, email_text, plan, **kwargs):
        seen.update(kwargs, user_id=user_id)
        return answers, status, None

    monkeypatch.setattr(reply_availability, "availability_answers", lookup)
    monkeypatch.setattr(reply_composer, "compose_structured_reply",
                        lambda text, plan, availability=None: str(availability))
    result = dr.preview_draft(
        dr.PreviewRequest(message_id="18abcdef0123456", time_zone="America/Chicago"),
        SimpleNamespace(), "user-calendar")
    assert result["calendar_status"] == status
    assert result["body"] == str(answers or None)
    assert seen["user_id"] == "user-calendar" and seen["time_zone"] == "America/Chicago"
    assert seen["received"].timestamp() == 0.01
