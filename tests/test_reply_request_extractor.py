"""Offline tests for AI-powered email request extraction."""

import json
from types import SimpleNamespace

import pytest

from api.reply_request_extractor import extract_reply_requests


EMAIL = """Hi,

Do you have experience building React dashboards?
Can you integrate third-party APIs?
Are you available Thursday at 2 PM Eastern?
What is your hourly rate?

Thanks,
Alex
"""


def mock_response(data):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=json.dumps(data))
            )
        ]
    )


def four_request_plan():
    return {
        "requests": [
            {
                "request": "Do you have React dashboard experience?",
                "kind": "question",
                "status": "needs_owner_input",
                "supporting_evidence": None,
                "owner_input_needed": "Describe React experience",
            },
            {
                "request": "Can you integrate third-party APIs?",
                "kind": "question",
                "status": "needs_owner_input",
                "supporting_evidence": None,
                "owner_input_needed": "Confirm API integration experience",
            },
            {
                "request": "Are you available Thursday at 2 PM Eastern?",
                "kind": "scheduling",
                "status": "needs_owner_input",
                "supporting_evidence": None,
                "owner_input_needed": "Confirm meeting availability",
            },
            {
                "request": "What is your hourly rate?",
                "kind": "question",
                "status": "needs_owner_input",
                "supporting_evidence": None,
                "owner_input_needed": "Provide hourly rate",
            },
        ]
    }


def test_extracts_four_independent_requests(monkeypatch):
    from api import quota

    monkeypatch.setattr(
        quota,
        "completion",
        lambda *args, **kwargs: mock_response(four_request_plan()),
    )

    plan = extract_reply_requests(EMAIL)

    assert len(plan.requests) == 4
    assert all(r.status == "needs_owner_input" for r in plan.requests)
    assert all(r.supporting_evidence is None for r in plan.requests)
    assert "React" in plan.requests[0].request
    assert "hourly rate" in plan.requests[3].request


def test_rejects_fabricated_evidence(monkeypatch):
    from api import quota

    data = {
        "requests": [
            {
                "request": "What is the meeting time?",
                "kind": "scheduling",
                "status": "supported",
                "supporting_evidence": "The meeting is at 9 AM.",
                "owner_input_needed": None,
            }
        ]
    }

    monkeypatch.setattr(
        quota,
        "completion",
        lambda *args, **kwargs: mock_response(data),
    )

    with pytest.raises(ValueError, match="ungrounded evidence"):
        extract_reply_requests(EMAIL)


def test_rejects_empty_email():
    with pytest.raises(ValueError, match="must not be empty"):
        extract_reply_requests("   ")


def test_rejects_invalid_plan(monkeypatch):
    from api import quota

    monkeypatch.setattr(
        quota,
        "completion",
        lambda *args, **kwargs: mock_response({"requests": "invalid"}),
    )

    with pytest.raises(ValueError):
        extract_reply_requests(EMAIL)


def test_blank_optional_evidence_is_normalized(monkeypatch):
    """Empty evidence is treated as null for unknown owner facts."""
    import json
    from types import SimpleNamespace
    from api.reply_request_extractor import extract_reply_requests

    def fake_completion(client, **kwargs):
        return SimpleNamespace(choices=[
            SimpleNamespace(message=SimpleNamespace(
                content=json.dumps({
                    "requests": [{
                        "request": "What is your hourly rate?",
                        "kind": "question",
                        "status": "needs_owner_input",
                        "supporting_evidence": "   ",
                        "owner_input_needed": "Hourly rate",
                    }]
                })
            ))
        ])

    monkeypatch.setattr("api.quota.completion", fake_completion)

    plan = extract_reply_requests("What is your hourly rate?")

    assert len(plan.requests) == 1
    assert plan.requests[0].supporting_evidence is None
    assert plan.requests[0].owner_input_needed == "Hourly rate"


def test_blank_optional_owner_input_is_normalized(monkeypatch):
    """Blank owner input is treated as null for supported requests."""
    import json
    from types import SimpleNamespace
    from api.reply_request_extractor import extract_reply_requests

    def fake_completion(client, **kwargs):
        return SimpleNamespace(choices=[
            SimpleNamespace(message=SimpleNamespace(
                content=json.dumps({
                    "requests": [{
                        "request": "Did the sender mention Thursday?",
                        "kind": "question",
                        "status": "supported",
                        "supporting_evidence": "Thursday",
                        "owner_input_needed": "",
                    }]
                })
            ))
        ])

    monkeypatch.setattr("api.quota.completion", fake_completion)

    plan = extract_reply_requests("Did the sender mention Thursday?")

    assert len(plan.requests) == 1
    assert plan.requests[0].owner_input_needed is None


def test_missing_required_owner_input_still_rejected(monkeypatch):
    """Normalization must not fabricate missing owner information."""
    import json
    from types import SimpleNamespace
    import pytest
    from pydantic import ValidationError
    from api.reply_request_extractor import extract_reply_requests

    def fake_completion(client, **kwargs):
        return SimpleNamespace(choices=[
            SimpleNamespace(message=SimpleNamespace(
                content=json.dumps({
                    "requests": [{
                        "request": "What is your hourly rate?",
                        "kind": "question",
                        "status": "needs_owner_input",
                        "supporting_evidence": "",
                        "owner_input_needed": "",
                    }]
                })
            ))
        ])

    monkeypatch.setattr("api.quota.completion", fake_completion)

    with pytest.raises(ValidationError):
        extract_reply_requests("What is your hourly rate?")


def test_missing_supported_evidence_still_rejected(monkeypatch):
    """Normalization must not invent evidence for supported claims."""
    import json
    from types import SimpleNamespace
    import pytest
    from pydantic import ValidationError
    from api.reply_request_extractor import extract_reply_requests

    def fake_completion(client, **kwargs):
        return SimpleNamespace(choices=[
            SimpleNamespace(message=SimpleNamespace(
                content=json.dumps({
                    "requests": [{
                        "request": "Did the sender mention Thursday?",
                        "kind": "question",
                        "status": "supported",
                        "supporting_evidence": "",
                        "owner_input_needed": None,
                    }]
                })
            ))
        ])

    monkeypatch.setattr("api.quota.completion", fake_completion)

    with pytest.raises(ValidationError):
        extract_reply_requests("Did the sender mention Thursday?")
