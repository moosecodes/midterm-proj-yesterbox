"""Offline tests for structured AI email composition."""

import json
from types import SimpleNamespace

import pytest

from api.reply_composer import compose_structured_reply
from api.reply_planning import ReplyPlan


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


def fake_response(payload):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=json.dumps(payload)
                )
            )
        ]
    )


def test_composes_and_verifies_structured_reply(monkeypatch, plan):
    calls = []

    def fake_completion(client, **kwargs):
        calls.append(kwargs)
        assert kwargs["response_format"] == {"type": "json_object"}

        if len(calls) == 1:
            return fake_response({
                "greeting": "Hi Alex,",
                "answers": [
                    {
                        "request_id": "R1",
                        "text": "React: [DESCRIBE REACT EXPERIENCE].",
                        "placeholder": "[DESCRIBE REACT EXPERIENCE]",
                    },
                    {
                        "request_id": "R2",
                        "text": "Rate: [ENTER HOURLY RATE].",
                        "placeholder": "[ENTER HOURLY RATE]",
                    },
                ],
                "closing": "",
            })

        return fake_response({
            "results": [
                {"request_id": "R1", "relevant": True, "complete": True, "grounded": True},
                {"request_id": "R2", "relevant": True, "complete": True, "grounded": True},
            ]
        })

    monkeypatch.setattr("api.quota.completion", fake_completion)

    result = compose_structured_reply(
        "Please describe your React experience and hourly rate.",
        plan,
    )

    assert "React: [DESCRIBE REACT EXPERIENCE]" in result
    assert "Rate: [ENTER HOURLY RATE]" in result
    assert len(calls) == 2


def test_semantic_rejection_prevents_preview(monkeypatch, plan):
    calls = []

    def fake_completion(client, **kwargs):
        calls.append(kwargs)

        if len(calls) == 1:
            return fake_response({
                "greeting": "",
                "answers": [
                    {
                        "request_id": "R1",
                        "text": "Shoe size: [ENTER SHOE SIZE].",
                        "placeholder": "[ENTER SHOE SIZE]",
                    },
                    {
                        "request_id": "R2",
                        "text": "Favorite movie: [ENTER FAVORITE MOVIE].",
                        "placeholder": "[ENTER FAVORITE MOVIE]",
                    },
                ],
                "closing": "",
            })

        return fake_response({
            "results": [
                {"request_id": "R1", "relevant": False, "complete": False, "grounded": True},
                {"request_id": "R2", "relevant": False, "complete": False, "grounded": True},
            ]
        })

    monkeypatch.setattr("api.quota.completion", fake_completion)

    with pytest.raises(ValueError, match="SEMANTIC_MISMATCH"):
        compose_structured_reply("React experience and rate?", plan)

    assert len(calls) == 2


def test_missing_request_rejected_before_semantic_call(monkeypatch, plan):
    calls = []

    def fake_completion(client, **kwargs):
        calls.append(kwargs)
        return fake_response({
            "greeting": "",
            "answers": [
                {
                    "request_id": "R1",
                    "text": "React: [DESCRIBE EXPERIENCE].",
                    "placeholder": "[DESCRIBE EXPERIENCE]",
                }
            ],
            "closing": "",
        })

    monkeypatch.setattr("api.quota.completion", fake_completion)

    with pytest.raises(ValueError, match="Missing or unexpected"):
        compose_structured_reply("React experience and rate?", plan)

    assert len(calls) == 1


def test_invalid_json_rejected(monkeypatch, plan):
    def fake_completion(client, **kwargs):
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content="{invalid JSON")
                )
            ]
        )

    monkeypatch.setattr("api.quota.completion", fake_completion)

    with pytest.raises(ValueError, match="Invalid structured composition"):
        compose_structured_reply("React experience and rate?", plan)


def test_structured_composer_records_tenant_usage(
    monkeypatch, tmp_path, plan
):
    """Composition and verification charge the same tenant."""
    from api import usage
    from yesterbox_ai import MODEL
    from api import reply_semantic_validator

    monkeypatch.setenv(
        "YESTERBOX_USAGE_DB",
        str(tmp_path / "structured-usage.sqlite3"),
    )
    monkeypatch.setenv("YESTERBOX_AI_DAILY_USD", "0.05")
    monkeypatch.setenv("YESTERBOX_AI_MONTHLY_USD", "0.50")
    monkeypatch.setenv("YESTERBOX_PRICED_MODEL", MODEL)
    monkeypatch.setenv(
        "YESTERBOX_PRICE_INPUT_PER_1M_USD", "1"
    )
    monkeypatch.setenv(
        "YESTERBOX_PRICE_OUTPUT_PER_1M_USD", "1"
    )

    class FakeClient:
        def __init__(self):
            self.calls = 0
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=self.create)
            )

        def with_options(self, **kwargs):
            assert kwargs == {"max_retries": 0}
            return self

        def create(self, **kwargs):
            self.calls += 1

            if self.calls == 1:
                content = {
                    "greeting": "Hi Alex,",
                    "answers": [
                        {
                            "request_id": "R1",
                            "text": "React: [DESCRIBE REACT EXPERIENCE].",
                            "placeholder": "[DESCRIBE REACT EXPERIENCE]",
                        },
                        {
                            "request_id": "R2",
                            "text": "Rate: [ENTER HOURLY RATE].",
                            "placeholder": "[ENTER HOURLY RATE]",
                        },
                    ],
                    "closing": "",
                }
            else:
                content = {
                    "results": [
                        {
                            "request_id": "R1",
                            "relevant": True,
                            "complete": True, "grounded": True,
                        },
                        {
                            "request_id": "R2",
                            "relevant": True,
                            "complete": True, "grounded": True,
                        },
                    ]
                }

            return SimpleNamespace(
                model=MODEL,
                usage=SimpleNamespace(
                    prompt_tokens=100,
                    completion_tokens=20,
                ),
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content=json.dumps(content)
                        )
                    )
                ],
            )

    client = FakeClient()

    monkeypatch.setattr(
        "yesterbox_ai.client", client
    )
    monkeypatch.setattr(
        reply_semantic_validator,
        "validate_reply_mapping",
        reply_semantic_validator.validate_reply_mapping,
    )

    with usage.usage_scope(
        "structured-preview-owner",
        operation="draft_preview",
    ):
        result = compose_structured_reply(
            "Please describe your React experience and hourly rate.",
            plan,
        )

    assert client.calls == 2
    assert "[DESCRIBE REACT EXPERIENCE]" in result
    assert "[ENTER HOURLY RATE]" in result

    summary = usage.summarize_owner(
        "structured-preview-owner"
    )

    assert summary["calls"] == 2
    assert summary["prompt_tokens"] == 200
    assert summary["completion_tokens"] == 40
    assert summary["fully_priced"] is True

    assert usage.summarize_owner(
        "another-owner"
    )["calls"] == 0
