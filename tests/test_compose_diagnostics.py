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

    bad = '{"answers": [{"request_id": "R1", "text": "%s", "placeholder": ""}]}' % SECRET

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
    assert "answers.0.placeholder:string_pattern_mismatch" in text
    assert SECRET not in text
