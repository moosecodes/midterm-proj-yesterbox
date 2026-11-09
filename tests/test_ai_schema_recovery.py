"""Offline regression tests for bounded reply-plan and reply-schema recovery."""

import json
from types import SimpleNamespace

import pytest

from api.reply_request_extractor import extract_reply_requests
from api.reply_composer import compose_structured_reply
from api.reply_planning import ReplyPlan


EMAIL = "Please confirm receipt of this email."
PLAN = {
    "requests": [{
        "request": "Confirm receipt",
        "kind": "action",
        "status": "supported",
        "supporting_evidence": "Please confirm receipt of this email.",
        "owner_input_needed": None,
    }]
}
REPLY = {
    "greeting": "",
    "answers": [{
        "request_id": "R1",
        "text": "Thank you for your email. I confirm receipt.",
        "placeholder": None,
    }],
    "closing": "",
}
EVALUATION = {
    "results": [{
        "request_id": "R1",
        "relevant": True,
        "complete": True,
        "grounded": True,
    }]
}


def response(content):
    return SimpleNamespace(choices=[SimpleNamespace(
        message=SimpleNamespace(content=content)
    )])


def test_extractor_recovers_from_malformed_json(monkeypatch):
    calls = []

    def fake_completion(client, **kwargs):
        calls.append(kwargs)
        return response("not JSON") if len(calls) == 1 else response(json.dumps(PLAN))

    monkeypatch.setattr("api.quota.completion", fake_completion)
    plan = extract_reply_requests(EMAIL)
    assert len(plan.requests) == 1
    assert plan.requests[0].status == "supported"
    assert len(calls) == 2
    assert "previous reply plan" in calls[1]["messages"][0]["content"].lower()
    assert "not JSON" not in str(calls[1]["messages"])


def test_extractor_repairs_invalid_owner_evidence_combination(monkeypatch):
    invalid = {"requests": [{
        "request": "Confirm receipt",
        "kind": "action",
        "status": "needs_owner_input",
        "supporting_evidence": "Please confirm receipt of this email.",
        "owner_input_needed": "Confirm receipt",
    }]}
    calls = []

    def fake_completion(client, **kwargs):
        calls.append(kwargs)
        return response(json.dumps(invalid if len(calls) == 1 else PLAN))

    monkeypatch.setattr("api.quota.completion", fake_completion)
    plan = extract_reply_requests(EMAIL)
    assert plan.requests[0].status == "supported"
    assert len(calls) == 2


def test_extractor_repairs_unquoted_evidence(monkeypatch):
    invalid = {"requests": [{**PLAN["requests"][0], "supporting_evidence": "Made up quote"}]}
    calls = []

    def fake_completion(client, **kwargs):
        calls.append(kwargs)
        return response(json.dumps(invalid if len(calls) == 1 else PLAN))

    monkeypatch.setattr("api.quota.completion", fake_completion)
    assert extract_reply_requests(EMAIL).requests[0].supporting_evidence in EMAIL
    assert len(calls) == 2


def test_extractor_never_approves_two_invalid_results(monkeypatch):
    calls = []

    def fake_completion(client, **kwargs):
        calls.append(kwargs)
        return response("not JSON")

    monkeypatch.setattr("api.quota.completion", fake_completion)
    with pytest.raises(ValueError):
        extract_reply_requests(EMAIL)
    assert len(calls) == 2


def test_extractor_does_not_retry_quota_failure(monkeypatch):
    from api.quota import BudgetExceeded
    calls = []

    def fake_completion(client, **kwargs):
        calls.append(kwargs)
        raise BudgetExceeded("limit")

    monkeypatch.setattr("api.quota.completion", fake_completion)
    with pytest.raises(BudgetExceeded):
        extract_reply_requests(EMAIL)
    assert len(calls) == 1


def test_structured_composer_repairs_schema_once_then_verifies(monkeypatch):
    calls = []

    def fake_completion(client, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            return response("{bad json")
        if len(calls) == 2:
            return response(json.dumps(REPLY))
        if len(calls) == 3:
            return response(json.dumps(EVALUATION))
        pytest.fail("Unexpected extra model call")

    monkeypatch.setattr("api.quota.completion", fake_completion)
    result = compose_structured_reply(EMAIL, ReplyPlan.model_validate(PLAN))
    assert "confirm receipt" in result.lower()
    assert len(calls) == 3
    repair_messages = calls[1]["messages"]
    assert "required structured JSON schema" in repair_messages[-1]["content"]
    assert EMAIL in repair_messages[1]["content"]
    assert "{bad json" not in str(repair_messages)


def test_structured_composer_two_invalid_attempts_fail_closed(monkeypatch):
    calls = []

    def fake_completion(client, **kwargs):
        calls.append(kwargs)
        return response("{bad json")

    monkeypatch.setattr("api.quota.completion", fake_completion)
    with pytest.raises(ValueError, match="Invalid structured composition response"):
        compose_structured_reply(EMAIL, ReplyPlan.model_validate(PLAN))
    assert len(calls) == 2


def test_structured_composer_does_not_retry_service_error(monkeypatch):
    calls = []

    def fake_completion(client, **kwargs):
        calls.append(kwargs)
        raise ConnectionError("model unreachable")

    monkeypatch.setattr("api.quota.completion", fake_completion)
    with pytest.raises(ConnectionError):
        compose_structured_reply(EMAIL, ReplyPlan.model_validate(PLAN))
    assert len(calls) == 1


def test_structured_composer_repairs_valid_json_with_invalid_schema(monkeypatch):
    calls = []

    def fake_completion(client, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            # Valid JSON, but placeholder must be a bracketed label.
            return response(json.dumps({
                **REPLY,
                "answers": [{**REPLY["answers"][0], "placeholder": "invalid"}],
            }))
        if len(calls) == 2:
            return response(json.dumps(REPLY))
        if len(calls) == 3:
            return response(json.dumps(EVALUATION))
        pytest.fail("Unexpected extra model call")

    monkeypatch.setattr("api.quota.completion", fake_completion)
    result = compose_structured_reply(EMAIL, ReplyPlan.model_validate(PLAN))
    assert "confirm receipt" in result.lower()
    assert len(calls) == 3
