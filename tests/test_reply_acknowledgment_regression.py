"""Regression tests for receipt acknowledgments in reply planning."""

import pytest
from pydantic import ValidationError

from api.reply_planning import ReplyPlan, ReplyRequest
from api.reply_mapping import (
    ReplyAnswer,
    StructuredReply,
    validate_reply_mapping,
)

ACKNOWLEDGMENT = "Please confirm that you've received this email."


def test_receipt_acknowledgment_is_supported():
    plan = ReplyPlan(
        requests=[
            ReplyRequest(
                request="Confirm receipt of the email",
                kind="action",
                status="supported",
                supporting_evidence=ACKNOWLEDGMENT,
                owner_input_needed=None,
            )
        ]
    )

    assert plan.requests[0].status == "supported"
    assert plan.requests[0].supporting_evidence == ACKNOWLEDGMENT


def test_supported_acknowledgment_requires_evidence():
    with pytest.raises(ValidationError):
        ReplyRequest(
            request="Confirm receipt of the email",
            kind="action",
            status="supported",
            supporting_evidence=None,
            owner_input_needed=None,
        )


def test_acknowledgment_maps_without_owner_placeholder():
    plan = ReplyPlan(
        requests=[
            ReplyRequest(
                request="Confirm receipt",
                kind="action",
                status="supported",
                supporting_evidence=ACKNOWLEDGMENT,
            )
        ]
    )

    reply = StructuredReply(
        greeting="Hello Alex,",
        answers=[
            ReplyAnswer(
                request_id="R1",
                text="Thank you for your email. I have received your inquiry.",
                placeholder=None,
            )
        ],
        closing="Best regards,",
    )

    validate_reply_mapping(reply, plan)


def test_unknown_meeting_availability_requires_owner_input():
    with pytest.raises(ValidationError):
        ReplyRequest(
            request="Confirm Tuesday meeting availability",
            kind="scheduling",
            status="needs_owner_input",
            supporting_evidence=None,
            owner_input_needed=None,
        )
