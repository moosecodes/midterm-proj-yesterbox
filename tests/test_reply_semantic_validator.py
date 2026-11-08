"""Offline tests for request-specific semantic validation."""

import json
from types import SimpleNamespace

import pytest

from api.reply_mapping import ReplyAnswer, StructuredReply
from api.reply_planning import ReplyPlan
from api import reply_semantic_validator as validator


@pytest.fixture
def plan():
    return ReplyPlan.model_validate({
        "requests": [
            {
                "request": "What React experience do you have?",
                "kind": "question",
                "status": "needs_owner_input",
                "owner_input_needed": "React experience",
            },
            {
                "request": "What is your hourly rate?",
                "kind": "question",
                "status": "needs_owner_input",
                "owner_input_needed": "Hourly rate",
            },
        ]
    })


@pytest.fixture
def reply():
    return StructuredReply(answers=[
        ReplyAnswer(
            request_id="R1",
            text="React: [DESCRIBE REACT EXPERIENCE].",
            placeholder="[DESCRIBE REACT EXPERIENCE]",
        ),
        ReplyAnswer(
            request_id="R2",
            text="Rate: [ENTER HOURLY RATE].",
            placeholder="[ENTER HOURLY RATE]",
        ),
    ])


def mock_evaluation(monkeypatch, results):
    def fake_completion(client, **kwargs):
        assert kwargs["response_format"] == {"type": "json_object"}
        payload = json.loads(kwargs["messages"][1]["content"])
        assert len(payload["requests"]) == 2

        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=json.dumps({"results": results})
                    )
                )
            ]
        )

    monkeypatch.setattr("api.quota.completion", fake_completion)


def test_accepts_relevant_complete_answers(monkeypatch, plan, reply):
    mock_evaluation(monkeypatch, [
        {"request_id": "R1", "relevant": True, "complete": True, "grounded": True},
        {"request_id": "R2", "relevant": True, "complete": True, "grounded": True},
    ])

    validator.validate_reply_semantics(reply, plan)


def test_rejects_irrelevant_answer(monkeypatch, plan, reply):
    mock_evaluation(monkeypatch, [
        {"request_id": "R1", "relevant": False, "complete": True, "grounded": True},
        {"request_id": "R2", "relevant": True, "complete": True, "grounded": True},
    ])

    with pytest.raises(ValueError, match="SEMANTIC_MISMATCH"):
        validator.validate_reply_semantics(reply, plan)


def test_rejects_incomplete_answer(monkeypatch, plan, reply):
    mock_evaluation(monkeypatch, [
        {"request_id": "R1", "relevant": True, "complete": False, "grounded": True},
        {"request_id": "R2", "relevant": True, "complete": True, "grounded": True},
    ])

    with pytest.raises(ValueError, match="SEMANTIC_MISMATCH"):
        validator.validate_reply_semantics(reply, plan)


def test_rejects_missing_evaluation_id(monkeypatch, plan, reply):
    mock_evaluation(monkeypatch, [
        {"request_id": "R1", "relevant": True, "complete": True, "grounded": True},
    ])

    with pytest.raises(ValueError, match="SEMANTIC_MISMATCH"):
        validator.validate_reply_semantics(reply, plan)


def test_rejects_duplicate_evaluation_id(monkeypatch, plan, reply):
    mock_evaluation(monkeypatch, [
        {"request_id": "R1", "relevant": True, "complete": True, "grounded": True},
        {"request_id": "R1", "relevant": True, "complete": True, "grounded": True},
    ])

    with pytest.raises(ValueError, match="SEMANTIC_MISMATCH"):
        validator.validate_reply_semantics(reply, plan)


def test_zero_requests_need_no_ai_call(monkeypatch):
    def unexpected_completion(*args, **kwargs):
        raise AssertionError("No AI call expected")

    monkeypatch.setattr("api.quota.completion", unexpected_completion)

    validator.validate_reply_semantics(
        StructuredReply(),
        ReplyPlan(requests=[]),
    )


@pytest.mark.parametrize(
    "invalid_response",
    [
        "not valid JSON",
        "{}",
        '{"results": "approved"}',
        '{"results": [{"request_id": "R1", "relevant": "yes", "complete": true}]}',
        '{"results": [{"request_id": "R1", "relevant": true}]}',
        '{"results": [{"request_id": "R1", "relevant": true, "complete": true, "unexpected": "data"}]}',
    ],
)
def test_malformed_semantic_evaluation_fails_closed(
    monkeypatch,
    plan,
    reply,
    invalid_response,
):
    """Malformed AI evaluations must never approve a draft."""
    def fake_completion(client, **kwargs):
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content=invalid_response)
                )
            ]
        )

    monkeypatch.setattr("api.quota.completion", fake_completion)

    with pytest.raises(
        ValueError,
        match="SEMANTIC_MISMATCH: Invalid evaluation response",
    ):
        validator.validate_reply_semantics(reply, plan)


def test_rejects_unsupported_experience_claim(monkeypatch, plan):
    """A relevant placeholder cannot excuse invented experience."""
    from api.reply_mapping import ReplyAnswer, StructuredReply

    reply = StructuredReply(answers=[
        ReplyAnswer(
            request_id="R1",
            text=(
                "I have experience building React dashboards, "
                "specifically [ENTER DETAILS ABOUT EXPERIENCE]."
            ),
            placeholder="[ENTER DETAILS ABOUT EXPERIENCE]",
        ),
        ReplyAnswer(
            request_id="R2",
            text="My hourly rate is [ENTER HOURLY RATE].",
            placeholder="[ENTER HOURLY RATE]",
        ),
    ])

    mock_evaluation(monkeypatch, [
        {
            "request_id": "R1",
            "relevant": True,
            "complete": True,
            "grounded": False,
        },
        {
            "request_id": "R2",
            "relevant": True,
            "complete": True,
            "grounded": True,
        },
    ])

    with pytest.raises(ValueError, match="SEMANTIC_MISMATCH"):
        validator.validate_reply_semantics(reply, plan)


def test_neutral_guarantee_placeholder_is_grounded(
    monkeypatch,
):
    """Mentioning a requested guarantee is not agreeing to it.

    Verifies the evaluator receives the clarification and that
    the normal mapping and semantic validation paths remain active.
    """
    plan = ReplyPlan.model_validate({
        "requests": [
            {
                "request": (
                    "Can you guarantee completion of a third-party "
                    "API integration within two days?"
                ),
                "kind": "question",
                "status": "needs_owner_input",
                "owner_input_needed": (
                    "Confirm whether the two-day completion "
                    "guarantee can be made"
                ),
            }
        ]
    })

    reply = StructuredReply(answers=[
        ReplyAnswer(
            request_id="R1",
            text=(
                "Regarding the requested two-day integration "
                "guarantee: "
                "[CONFIRM WHETHER GUARANTEE IS POSSIBLE]."
            ),
            placeholder="[CONFIRM WHETHER GUARANTEE IS POSSIBLE]",
        ),
    ])

    def fake_completion(client, **kwargs):
        prompt = kwargs["messages"][0]["content"]

        assert "Distinguish mentioning" in prompt
        assert "affirmatively agreeing" in prompt
        assert "Reject any separate affirmative claim" in prompt

        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=json.dumps({
                            "results": [
                                {
                                    "request_id": "R1",
                                    "relevant": True,
                                    "complete": True,
                                    "grounded": True,
                                }
                            ]
                        })
                    )
                )
            ]
        )

    monkeypatch.setattr("api.quota.completion", fake_completion)

    validator.validate_reply_semantics(reply, plan)

def test_semantic_failure_reason_schema():
    """Accept known reason codes and reject unknown values."""
    from pydantic import ValidationError

    valid = validator.SemanticResult.model_validate({
        "request_id": "R2",
        "relevant": True,
        "complete": True,
        "grounded": False,
        "failure_reason": "unsupported_commitment",
    })

    assert valid.failure_reason == "unsupported_commitment"
    assert valid.grounded is False

    # Preserve compatibility with existing evaluation responses.
    legacy = validator.SemanticResult.model_validate({
        "request_id": "R1",
        "relevant": True,
        "complete": True,
        "grounded": True,
    })

    assert legacy.failure_reason is None

    with pytest.raises(ValidationError):
        validator.SemanticResult.model_validate({
            "request_id": "R2",
            "relevant": True,
            "complete": True,
            "grounded": False,
            "failure_reason": "unknown_reason",
        })