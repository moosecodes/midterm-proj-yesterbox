"""Offline validation tests for structured reply planning."""

import pytest
from pydantic import ValidationError

from api.reply_planning import ReplyPlan, ReplyRequest


def test_supported_request_requires_evidence():
    with pytest.raises(ValidationError):
        ReplyRequest(
            request="Can you provide the project requirements?",
            kind="information",
            status="supported",
            supporting_evidence=None,
            owner_input_needed=None,
        )


def test_supported_request_accepts_evidence():
    request = ReplyRequest(
        request="What time is the meeting?",
        kind="scheduling",
        status="supported",
        supporting_evidence="The meeting starts at 2 PM Eastern.",
        owner_input_needed=None,
    )

    assert request.status == "supported"


def test_unknown_owner_information_requires_description():
    with pytest.raises(ValidationError):
        ReplyRequest(
            request="What is your hourly rate?",
            kind="question",
            status="needs_owner_input",
            supporting_evidence=None,
            owner_input_needed=None,
        )


def test_unknown_owner_information_cannot_claim_evidence():
    with pytest.raises(ValidationError):
        ReplyRequest(
            request="Are you available Thursday?",
            kind="scheduling",
            status="needs_owner_input",
            supporting_evidence="The sender requested Thursday.",
            owner_input_needed="Confirm availability",
        )


def test_multiple_requests_preserve_order():
    plan = ReplyPlan(
        requests=[
            ReplyRequest(
                request="Do you have React experience?",
                kind="question",
                status="needs_owner_input",
                owner_input_needed="Describe React experience",
            ),
            ReplyRequest(
                request="What is your hourly rate?",
                kind="question",
                status="needs_owner_input",
                owner_input_needed="Provide hourly rate",
            ),
        ]
    )

    assert len(plan.requests) == 2
    assert plan.requests[0].request.startswith("Do you")
    assert plan.requests[1].request.startswith("What")


def test_empty_plan_accepted():
    plan = ReplyPlan(requests=[])
    assert plan.requests == []


def test_unexpected_fields_rejected():
    with pytest.raises(ValidationError):
        ReplyRequest(
            request="Can we meet?",
            kind="scheduling",
            status="needs_owner_input",
            owner_input_needed="Confirm availability",
            invented_fact="I am available",
        )
