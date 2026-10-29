"""Offline validation tests. No Gmail or OpenAI network calls."""

import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from yesterbox_reply_evaluation import (  # noqa: E402
    evaluate_reply,
    validate_evaluation,
    print_evaluation,
)


def sample(**overrides):
    data = {
        "Relevance": {"score": 5, "justification": "Answers the question."},
        "Clarity": {"score": 4, "justification": "Clear and concise."},
        "Actionability": {"score": 5, "justification": "Confirms receipt."},
        "Factual Accuracy": {"score": 5, "justification": "All claims are grounded."},
        "Strengths": "Answers directly.",
        "Improvements": "None required.",
        "Overall_Justification": "Appropriate acknowledgment.",
    }
    data.update(overrides)
    return data


def fake_client(content):
    c = Mock()
    c.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
    )
    return c


class ReplyEvaluationTests(unittest.TestCase):
    def test_accepts_valid_output(self):
        data = sample()
        self.assertIs(validate_evaluation(data), data)

    def test_rejects_missing_field(self):
        data = sample()
        del data["Strengths"]
        with self.assertRaises(ValueError):
            validate_evaluation(data)

    def test_rejects_extra_fields(self):
        with self.assertRaises(ValueError):
            validate_evaluation(sample(Unrecognized="unexpected"))

    def test_rejects_null_and_array(self):
        for value in (None, [], "no"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_evaluation(value)

    def test_rejects_invalid_scores(self):
        for value in (0, 6, "5", 4.0, True, None):
            d = sample()
            d["Clarity"] = {"score": value, "justification": "Test."}
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_evaluation(d)

    def test_rejects_bad_dimension_object(self):
        for bad in ("great", {}, {"score": 5}, {"score": 5, "justification": "x", "extra": 0}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_evaluation(sample(Relevance=bad))

    def test_rejects_empty_text_fields(self):
        for key in ("Strengths", "Improvements", "Overall_Justification"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_evaluation(sample(**{key: "  "}))

    def test_rejects_empty_justification(self):
        d = sample()
        d["Clarity"] = {"score": 2, "justification": ""}
        with self.assertRaises(ValueError):
            validate_evaluation(d)

    def test_calls_openai_in_json_mode(self):
        client = fake_client(json.dumps(sample()))
        result = evaluate_reply("Subject", "Original email", "Draft", client=client)
        self.assertEqual(result["Relevance"]["score"], 5)
        kwargs = client.chat.completions.create.call_args.kwargs
        self.assertEqual(kwargs["response_format"], {"type": "json_object"})
        self.assertEqual(kwargs["temperature"], 0)
        self.assertIn("Original email", kwargs["messages"][1]["content"])
        self.assertIn("Draft", kwargs["messages"][1]["content"])
        self.assertNotIn("send", client.mock_calls[0][0])

    def test_factual_accuracy_is_required(self):
        result = sample()
        result.pop("Factual Accuracy")
        with self.assertRaisesRegex(ValueError, "Evaluation keys"):
            validate_evaluation(result)

    def test_rejects_invalid_factual_accuracy_score(self):
        for score in (0, 6, True, "5", None):
            result = sample()
            result["Factual Accuracy"]["score"] = score
            with self.subTest(score=score), self.assertRaisesRegex(ValueError, "Factual Accuracy"):
                validate_evaluation(result)

    def test_judge_prompt_distinguishes_email_from_attachment_receipt(self):
        from yesterbox_reply_evaluation import JUDGE_PROMPT
        self.assertIn("confirming receipt of an email is different", JUDGE_PROMPT)
        self.assertIn("not assume an attachment", JUDGE_PROMPT)
        self.assertIn("unsupported claim", JUDGE_PROMPT)

    def test_rejects_malformed_model_json(self):
        with self.assertRaisesRegex(ValueError, "invalid evaluation JSON"):
            evaluate_reply("a", "b", "c", client=fake_client("{oops"))

    def test_rejects_model_null_json(self):
        with self.assertRaises(ValueError):
            evaluate_reply("a", "b", "c", client=fake_client("null"))

    def test_rejects_empty_model_response(self):
        with self.assertRaisesRegex(ValueError, "empty evaluation"):
            evaluate_reply("a", "b", "c", client=fake_client(""))

    def test_no_reply_or_empty_draft_makes_no_api_call(self):
        client = Mock()
        for reply in ("NO_REPLY", "  "):
            with self.subTest(reply=reply), self.assertRaises(ValueError):
                evaluate_reply("a", "b", reply, client=client)
        client.chat.completions.create.assert_not_called()

    def test_prints_expected_scales(self):
        from io import StringIO
        from contextlib import redirect_stdout
        output = StringIO()
        with redirect_stdout(output):
            print_evaluation(sample())
        self.assertIn("Relevance: 5/5", output.getvalue())
        self.assertIn("Factual Accuracy: 5/5", output.getvalue())
        self.assertIn("No Gmail drafts created", output.getvalue())

    def test_mock_request_never_calls_gmail(self):
        client = fake_client(json.dumps(sample()))
        evaluate_reply("subject", "email", "draft", client=client)
        names = [str(x) for x in client.mock_calls]
        self.assertFalse(any("users()" in name or "drafts()" in name for name in names))


if __name__ == "__main__":
    unittest.main()
