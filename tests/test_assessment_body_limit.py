"""Triage and reply drafting read the same amount of an email, and say so when cut.

No network and no credentials required.
"""
import pandas as pd

import yesterbox_ai
from api import message_detail
from api.main import build_assessment_item

VALID = {
    "category": yesterbox_ai.CATEGORIES[2], "priority": "low", "needs_reply": False,
    "summary": "A summary.", "recommended_action": "No action required", "deadline": None,
}


def _row(length):
    return {"sender": "a@example.com", "date_received": "11/12/2026",
            "subject": "Long", "body": "z" * length}


def test_assessment_and_reply_limits_are_the_same():
    assert yesterbox_ai.ASSESSMENT_BODY_LIMIT == message_detail._MAX_BODY_CHARS


def test_context_at_the_limit_is_complete_and_unmarked():
    row = _row(yesterbox_ai.ASSESSMENT_BODY_LIMIT)
    context = yesterbox_ai.email_context(row)
    assert context.endswith("z" * yesterbox_ai.ASSESSMENT_BODY_LIMIT)
    assert "Yesterbox note" not in context
    assert yesterbox_ai.body_exceeds_assessment_limit(row) is False


def test_context_beyond_the_limit_is_cut_and_tells_the_model():
    row = _row(yesterbox_ai.ASSESSMENT_BODY_LIMIT + 1)
    context = yesterbox_ai.email_context(row)
    assert context.count("z") == yesterbox_ai.ASSESSMENT_BODY_LIMIT
    assert "longer than the 25,000 characters shown" in context
    assert yesterbox_ai.body_exceeds_assessment_limit(row) is True


def test_result_item_reports_truncation_per_message():
    frame = pd.DataFrame([
        {"email_id": "short", **_row(10)},
        {"email_id": "long", **_row(yesterbox_ai.ASSESSMENT_BODY_LIMIT + 5)},
    ]).set_index("email_id")
    assert build_assessment_item(frame, "short", dict(VALID)).body_truncated is False
    item = build_assessment_item(frame, "long", dict(VALID))
    assert item.body_truncated is True
    dumped = item.model_dump(mode="json")
    assert dumped["message_id"] == "long" and "body" not in dumped


def test_model_cannot_set_the_flag_itself():
    import pytest
    frame = pd.DataFrame([{"email_id": "short", **_row(10)}]).set_index("email_id")
    with pytest.raises(ValueError):
        build_assessment_item(frame, "short", {**VALID, "body_truncated": True})
