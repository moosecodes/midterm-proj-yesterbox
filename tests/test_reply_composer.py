"""Offline tests for the structured AI reply composer."""

import pytest

from api import reply_composer
from api.reply_planning import ReplyPlan


EMAIL = """Hi Alex,

Could you describe your React experience?
Can you integrate third-party APIs?
Are you available Thursday at 2 PM Eastern?
What is your hourly rate?
"""


@pytest.fixture
def plan():
    return ReplyPlan.model_validate({
        "requests": [
            {
                "request": "Describe React experience",
                "kind": "question",
                "status": "needs_owner_input",
                "owner_input_needed": "Describe relevant React experience",
            },
            {
                "request": "Confirm API integration capability",
                "kind": "question",
                "status": "needs_owner_input",
                "owner_input_needed": "Confirm API integration experience",
            },
            {
                "request": "Confirm Thursday meeting availability",
                "kind": "scheduling",
                "status": "needs_owner_input",
                "owner_input_needed": "Confirm availability",
            },
            {
                "request": "Provide hourly rate",
                "kind": "question",
                "status": "needs_owner_input",
                "owner_input_needed": "Provide hourly rate",
            },
        ]
    })


def test_composer_receives_original_email_and_all_requests(monkeypatch, plan):
    captured = {}

    def fake_ai(system_prompt, context):
        captured["prompt"] = system_prompt
        captured["context"] = context
        return (
        "Regarding React, [DESCRIBE EXPERIENCE]. "
        "For API integrations, [CONFIRM CAPABILITY]. "
        "For Thursday, [CONFIRM AVAILABILITY]. "
        "My hourly rate is [ENTER HOURLY RATE]."
    )

    monkeypatch.setattr(reply_composer, "ask_ai", fake_ai)

    result = reply_composer.compose_reply(EMAIL, plan)

    assert result == (
        "Regarding React, [DESCRIBE EXPERIENCE]. "
        "For API integrations, [CONFIRM CAPABILITY]. "
        "For Thursday, [CONFIRM AVAILABILITY]. "
        "My hourly rate is [ENTER HOURLY RATE]."
    )
    assert EMAIL in captured["context"]
    assert "Provide hourly rate" in captured["context"]
    assert "Confirm API integration capability" in captured["context"]
    assert "Confirm availability" in captured["context"]
    assert "Address every substantive request" in captured["prompt"]


def test_rejects_empty_email(plan):
    with pytest.raises(ValueError, match="must not be empty"):
        reply_composer.compose_reply(" ", plan)


def test_rejects_invalid_plan():
    with pytest.raises(TypeError):
        reply_composer.compose_reply(EMAIL, {"requests": []})


@pytest.mark.parametrize("response", ["", "   ", "x" * 8001])
def test_rejects_invalid_ai_output(monkeypatch, plan, response):
    monkeypatch.setattr(
        reply_composer,
        "ask_ai",
        lambda *_args: response,
    )

    with pytest.raises(ValueError, match="Invalid generated reply"):
        reply_composer.compose_reply(EMAIL, plan)


def test_composer_rejects_missing_owner_answers(monkeypatch, plan):
    """A draft cannot omit required owner-input placeholders."""
    monkeypatch.setattr(
        reply_composer,
        "ask_ai",
        lambda *_: "Hi Alex, thank you for your email.",
    )

    with pytest.raises(ValueError, match="MISSING_OWNER_INPUT"):
        reply_composer.compose_reply(EMAIL, plan)


def test_composer_rejects_unauthorized_followup(monkeypatch, plan):
    """Promises to follow up must not slip through validation."""
    reply = (
        "React: [DESCRIBE EXPERIENCE]. "
        "API integration: [CONFIRM CAPABILITY]. "
        "Meeting: [CONFIRM AVAILABILITY]. "
        "Rate: [ENTER HOURLY RATE]. "
        "I'll get back to you shortly."
    )

    monkeypatch.setattr(reply_composer, "ask_ai", lambda *_: reply)

    with pytest.raises(ValueError, match="UNAUTHORIZED_PROMISE"):
        reply_composer.compose_reply(EMAIL, plan)


def test_composer_rejects_unwanted_signature(monkeypatch, plan):
    reply = (
        "React: [DESCRIBE EXPERIENCE]. "
        "API integration: [CONFIRM CAPABILITY]. "
        "Meeting: [CONFIRM AVAILABILITY]. "
        "Rate: [ENTER HOURLY RATE].\n\n"
        "Best regards,\n[YOUR NAME]"
    )

    monkeypatch.setattr(reply_composer, "ask_ai", lambda *_: reply)

    with pytest.raises(ValueError, match="UNWANTED_SIGNATURE"):
        reply_composer.compose_reply(EMAIL, plan)


def test_composer_accepts_acknowledgment_without_requests(monkeypatch):
    """An email without requests should not require placeholders."""
    empty_plan = ReplyPlan(requests=[])

    monkeypatch.setattr(
        reply_composer,
        "ask_ai",
        lambda *_: "Hi Alex,\n\nThanks for letting me know!",
    )

    result = reply_composer.compose_reply(
        "Hi, just letting you know I received your proposal. Thanks!",
        empty_plan,
    )

    assert result == "Hi Alex,\n\nThanks for letting me know!"
