"""Rejected structured replies are logged by shape, never by content."""

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from api.reply_composer import _safe_finish_reason, _safe_validation_problems
from api.reply_mapping import StructuredReply

SECRET = "the-secret-salary-is-91000"


def _rejection(payload: str) -> ValidationError:
    with pytest.raises(ValidationError) as caught:
        StructuredReply.model_validate_json(payload)
    return caught.value


def test_reports_field_path_and_error_type():
    exc = _rejection(
        '{"answers": [{"request_id": "R1", "text": "Hello", "placeholder": ""}]}'
    )
    assert _safe_validation_problems(exc) == [
        "answers.0.placeholder:string_pattern_mismatch"
    ]


def test_never_includes_values_or_unknown_field_names():
    exc = _rejection(
        '{"answers": [{"request_id": "%s", "text": "%s"}], "%s": 1}'
        % (SECRET, SECRET, SECRET)
    )
    problems = _safe_validation_problems(exc)
    assert problems
    assert SECRET not in repr(problems)
    assert "<extra>:extra_forbidden" in problems


def test_invalid_json_and_empty_responses_are_distinguished():
    assert _safe_validation_problems(_rejection("not json " + SECRET)) == [
        "<root>:json_invalid"
    ]
    assert _safe_validation_problems(ValueError(SECRET)) == ["empty_response"]


def test_finish_reason_is_limited_to_known_values():
    def response(reason):
        return SimpleNamespace(choices=[SimpleNamespace(finish_reason=reason)])

    assert _safe_finish_reason(response("length")) == "length"
    assert _safe_finish_reason(response(SECRET)) == "other"
    assert _safe_finish_reason(SimpleNamespace(choices=[])) == "none"


def test_compose_logs_the_shape_of_a_rejected_reply(monkeypatch, caplog):
    import api.quota
    from api import reply_composer
    from api.reply_planning import ReplyPlan

    bad = (
        '{"answers": [{"request_id": "R1", "text": "%s", "placeholder": "[NOT IN TEXT]"}]}'
        % SECRET
    )

    def fake_completion(client, **kwargs):
        message = SimpleNamespace(content=bad)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message, finish_reason="stop")]
        )

    monkeypatch.setattr(api.quota, "completion", fake_completion)
    plan = ReplyPlan(requests=[])
    with caplog.at_level("WARNING", logger="yesterbox.reply_composer"):
        with pytest.raises(ValueError):
            reply_composer.compose_structured_reply("Subject: hi\n\nHello", plan)
    text = caplog.text
    assert "attempt=2" in text
    assert "finish_reason=stop" in text
    assert "answers.0:value_error" in text
    assert SECRET not in text


def _answers(placeholder, text):
    import json

    return json.dumps(
        {"answers": [{"request_id": "R1", "text": text, "placeholder": placeholder}]}
    )


def test_repair_rewrites_punctuation_and_case_in_placeholder_and_text():
    import json

    from api.reply_composer import repair_placeholder_format

    raw = _answers("[Who will present?]", "Finance section: [Who will present?]")
    fixed = json.loads(repair_placeholder_format(raw))["answers"][0]
    assert fixed["placeholder"] == "[WHO WILL PRESENT]"
    assert fixed["text"] == "Finance section: [WHO WILL PRESENT]"
    StructuredReply.model_validate_json(repair_placeholder_format(raw))


def test_repair_turns_empty_placeholder_into_null():
    import json

    from api.reply_composer import repair_placeholder_format

    fixed = json.loads(repair_placeholder_format(_answers("", "Done.")))
    assert fixed["answers"][0]["placeholder"] is None


def test_repair_leaves_valid_and_unfixable_replies_alone():
    from api.reply_composer import repair_placeholder_format

    valid = _answers("[ENTER RATE]", "Rate: [ENTER RATE]")
    assert repair_placeholder_format(valid) == valid
    missing = _answers("[Rate?]", "No placeholder in the text")
    assert repair_placeholder_format(missing) == missing
    assert repair_placeholder_format("not json") == "not json"
