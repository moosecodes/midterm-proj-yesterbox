"""Offline tests for structured reply request mapping."""

import pytest

from api.reply_mapping import (
    ReplyAnswer,
    StructuredReply,
    validate_reply_mapping,
)
from api.reply_planning import ReplyPlan


@pytest.fixture
def plan():
    return ReplyPlan.model_validate({
        "requests": [
            {
                "request": "What is your React experience?",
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


def answer(request_id, placeholder):
    return ReplyAnswer(
        request_id=request_id,
        text=f"Response: {placeholder}.",
        placeholder=placeholder,
    )


def test_complete_mapping_accepted(plan):
    reply = StructuredReply(answers=[
        answer("R1", "[DESCRIBE REACT EXPERIENCE]"),
        answer("R2", "[ENTER HOURLY RATE]"),
    ])

    validate_reply_mapping(reply, plan)


def test_missing_request_rejected(plan):
    reply = StructuredReply(answers=[
        answer("R1", "[DESCRIBE REACT EXPERIENCE]"),
    ])

    with pytest.raises(ValueError, match="Missing or unexpected"):
        validate_reply_mapping(reply, plan)


def test_duplicate_request_id_rejected(plan):
    reply = StructuredReply(answers=[
        answer("R1", "[DESCRIBE REACT EXPERIENCE]"),
        answer("R1", "[ENTER HOURLY RATE]"),
    ])

    with pytest.raises(ValueError, match="Duplicate request IDs"):
        validate_reply_mapping(reply, plan)


def test_reused_placeholder_rejected(plan):
    reply = StructuredReply(answers=[
        answer("R1", "[ENTER DETAILS]"),
        answer("R2", "[ENTER DETAILS]"),
    ])

    with pytest.raises(ValueError, match="Placeholder reused"):
        validate_reply_mapping(reply, plan)


def test_missing_owner_placeholder_rejected(plan):
    reply = StructuredReply(answers=[
        ReplyAnswer(
            request_id="R1",
            text="I will provide the details later.",
        ),
        answer("R2", "[ENTER HOURLY RATE]"),
    ])

    with pytest.raises(ValueError, match="requires an owner-input"):
        validate_reply_mapping(reply, plan)


def test_supported_answer_without_placeholder_accepted():
    supported_plan = ReplyPlan.model_validate({
        "requests": [{
            "request": "Can you confirm the sender requested Friday?",
            "kind": "question",
            "status": "supported",
            "supporting_evidence": "Friday",
        }]
    })

    reply = StructuredReply(answers=[
        ReplyAnswer(
            request_id="R1",
            text="You mentioned Friday in your email.",
        ),
    ])

    validate_reply_mapping(reply, supported_plan)


def test_zero_request_email_accepted():
    validate_reply_mapping(
        StructuredReply(greeting="Thanks for the update!"),
        ReplyPlan(requests=[]),
    )
