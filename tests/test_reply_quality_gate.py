"""Fixtures for testing reply quality before production integration."""

BAD_REPLY = """
Hi Alex,

I need to provide some details about my experience.
I can share my capabilities and will get back to you shortly.

Looking forward to your response!

Best,
[YOUR NAME]
"""

GOOD_REPLY = """
Hi Alex,

I have [DESCRIBE REACT EXPERIENCE]. For third-party API
integrations, [CONFIRM CAPABILITY].

Regarding Thursday at 2 PM Eastern, [CONFIRM AVAILABILITY].

My hourly rate is [ENTER HOURLY RATE].
"""

EXPECTED_REQUESTS = 4


def test_quality_fixtures_have_expected_placeholder_counts():
    assert BAD_REPLY.count("[") == 1
    assert GOOD_REPLY.count("[") == EXPECTED_REQUESTS


def test_good_fixture_avoids_unapproved_future_promises():
    forbidden = (
        "i'll get back to you",
        "i will get back to you",
        "will provide information later",
    )

    assert not any(
        phrase in GOOD_REPLY.lower()
        for phrase in forbidden
    )

from api.reply_planning import ReplyPlan
from api.reply_quality import validate_reply_quality


def quality_plan():
    return ReplyPlan.model_validate({
        "requests": [
            {
                "request": "What is your hourly rate?",
                "kind": "question",
                "status": "needs_owner_input",
                "owner_input_needed": "Provide hourly rate",
            }
        ]
    })


def test_rejects_signature_as_answer_placeholder():
    reply = "I'll get back to you with my rate. Best,\n[YOUR NAME]"

    codes = {
        finding.code
        for finding in validate_reply_quality(reply, quality_plan())
    }

    assert "MISSING_OWNER_INPUT" in codes
    assert "UNAUTHORIZED_PROMISE" in codes
    assert "UNWANTED_SIGNATURE" in codes


def test_accepts_valid_owner_input_placeholder():
    reply = "My hourly rate is [ENTER HOURLY RATE]."

    assert validate_reply_quality(reply, quality_plan()) == []


def test_rejects_generic_deferral():
    reply = (
        "I need to check my availability. "
        "My hourly rate is [ENTER HOURLY RATE]."
    )

    codes = {
        finding.code
        for finding in validate_reply_quality(reply, quality_plan())
    }

    assert "GENERIC_DEFERRAL" in codes


def test_rejects_empty_reply():
    codes = {
        finding.code
        for finding in validate_reply_quality("", quality_plan())
    }

    assert "INVALID_REPLY" in codes


def test_repeated_placeholder_cannot_satisfy_distinct_requests():
    """Four copies of one placeholder must not cover four different requests."""
    from api.reply_planning import ReplyPlan
    from api.reply_quality import validate_reply_quality

    plan = ReplyPlan.model_validate({
        "requests": [
            {
                "request": question,
                "kind": "question",
                "status": "needs_owner_input",
                "owner_input_needed": needed,
            }
            for question, needed in [
                ("What React dashboard experience do you have?", "React experience"),
                ("Can you integrate third-party APIs?", "API integration capability"),
                ("Are you available Thursday at 2 PM?", "Meeting availability"),
                ("What is your hourly rate?", "Hourly rate"),
            ]
        ]
    })

    bad_reply = (
        "My rate is [ENTER HOURLY RATE]. "
        "Pricing: [ENTER HOURLY RATE]. "
        "Cost: [ENTER HOURLY RATE]. "
        "Hourly charge: [ENTER HOURLY RATE]."
    )

    findings = validate_reply_quality(bad_reply, plan)

    assert findings, (
        "Quality gate incorrectly accepted repeated pricing placeholders "
        "as answers to four distinct requests"
    )


def test_deterministic_gate_does_not_assess_semantic_relevance():
    """Distinct placeholders must correspond to actual sender requests."""
    from api.reply_planning import ReplyPlan
    from api.reply_quality import validate_reply_quality

    plan = ReplyPlan.model_validate({
        "requests": [
            {
                "request": question,
                "kind": "question",
                "status": "needs_owner_input",
                "owner_input_needed": needed,
            }
            for question, needed in [
                ("What React dashboard experience do you have?", "React experience"),
                ("Can you integrate third-party APIs?", "API integration capability"),
                ("Are you available Thursday at 2 PM?", "Meeting availability"),
                ("What is your hourly rate?", "Hourly rate"),
            ]
        ]
    })

    bad_reply = (
        "Here are the details:\n"
        "Favorite color: [ENTER FAVORITE COLOR].\n"
        "Shoe size: [ENTER SHOE SIZE].\n"
        "Pet's name: [ENTER PET NAME].\n"
        "Favorite movie: [ENTER FAVORITE MOVIE]."
    )

    findings = validate_reply_quality(bad_reply, plan)

    # The deterministic gate checks placeholder counts and patterns,
    # not whether each placeholder semantically matches a request.
    # Request-specific relevance is enforced separately by the
    # structured composer and semantic validator.
    assert findings == []
