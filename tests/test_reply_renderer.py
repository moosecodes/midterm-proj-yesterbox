"""Offline regression tests for structured email reply rendering."""

import pytest

from api.reply_mapping import ReplyAnswer, StructuredReply
from api.reply_planning import ReplyPlan
from api.reply_renderer import render_structured_reply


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


def test_renderer_preserves_request_order(plan):
    reply = StructuredReply(
        greeting="Hi Alex,",
        answers=[
            ReplyAnswer(
                request_id="R2",
                text="My rate is [ENTER HOURLY RATE].",
                placeholder="[ENTER HOURLY RATE]",
            ),
            ReplyAnswer(
                request_id="R1",
                text="React: [DESCRIBE REACT EXPERIENCE].",
                placeholder="[DESCRIBE REACT EXPERIENCE]",
            ),
        ],
    )

    text = render_structured_reply(reply, plan)

    assert text.startswith("Hi Alex,")
    assert text.index("React:") < text.index("My rate")


def test_renderer_rejects_missing_request(plan):
    reply = StructuredReply(answers=[
        ReplyAnswer(
            request_id="R1",
            text="React: [DESCRIBE EXPERIENCE].",
            placeholder="[DESCRIBE EXPERIENCE]",
        )
    ])

    with pytest.raises(ValueError, match="Missing or unexpected"):
        render_structured_reply(reply, plan)


def test_renderer_rejects_unapproved_followup(plan):
    reply = StructuredReply(
        answers=[
            ReplyAnswer(
                request_id="R1",
                text="React: [DESCRIBE EXPERIENCE].",
                placeholder="[DESCRIBE EXPERIENCE]",
            ),
            ReplyAnswer(
                request_id="R2",
                text="Rate: [ENTER HOURLY RATE].",
                placeholder="[ENTER HOURLY RATE]",
            ),
        ],
        closing="I'll get back to you shortly.",
    )

    with pytest.raises(ValueError, match="UNAUTHORIZED_PROMISE"):
        render_structured_reply(reply, plan)


def test_renderer_handles_zero_requests():
    empty_plan = ReplyPlan(requests=[])

    reply = StructuredReply(
        greeting="Hi Alex,",
        closing="Thanks for the update!",
    )

    text = render_structured_reply(reply, empty_plan)

    assert text == "Hi Alex,\n\nThanks for the update!"


def test_renderer_rejects_empty_output():
    with pytest.raises(ValueError, match="INVALID_REPLY"):
        render_structured_reply(
            StructuredReply(),
            ReplyPlan(requests=[]),
        )


def test_renderer_rejects_semantically_unrelated_answers(
    plan, monkeypatch
):
    """Correct request IDs must not excuse unrelated answer content."""
    reply = StructuredReply(
        greeting="Hi Alex,",
        answers=[
            ReplyAnswer(
                request_id="R1",
                text="My shoe size is [ENTER SHOE SIZE].",
                placeholder="[ENTER SHOE SIZE]",
            ),
            ReplyAnswer(
                request_id="R2",
                text="My favorite movie is [ENTER FAVORITE MOVIE].",
                placeholder="[ENTER FAVORITE MOVIE]",
            ),
        ],
    )

    def reject_unrelated(candidate, request_plan):
        raise ValueError("SEMANTIC_MISMATCH: Unrelated responses")

    monkeypatch.setattr(
        "api.reply_semantic_validator.validate_reply_semantics",
        reject_unrelated,
    )

    with pytest.raises(ValueError, match="SEMANTIC_MISMATCH"):
        render_structured_reply(
            reply,
            plan,
            verify_semantics=True,
        )
