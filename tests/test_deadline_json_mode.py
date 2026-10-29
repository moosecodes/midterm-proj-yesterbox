"""Test that deadline review uses JSON mode without touching the live API."""
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

from yesterbox_deadline_report import ask_date_review_json


class DeadlineJsonModeTests(unittest.TestCase):
    def fake_module(self, *, text='{"ok": true}', finish_reason="stop"):
        client = MagicMock()
        choice = MagicMock()
        choice.finish_reason = finish_reason
        choice.message.content = text
        client.chat.completions.create.return_value.choices = [choice]
        return types.SimpleNamespace(MODEL="gpt-4o-mini", client=client)

    def test_enforces_json_mode(self):
        mod = self.fake_module()
        with patch.dict(sys.modules, {"yesterbox_ai": mod}):
            result = ask_date_review_json("Return a JSON object", "Review a date")
        self.assertEqual(result, '{"ok": true}')
        kwargs = mod.client.chat.completions.create.call_args.kwargs
        self.assertEqual(kwargs["response_format"], {"type": "json_object"})
        self.assertEqual(kwargs["model"], "gpt-4o-mini")
        self.assertEqual(kwargs["messages"][1]["content"], "Review a date")

    def test_rejects_truncated_response(self):
        mod = self.fake_module(text='{"incomplete":', finish_reason="length")
        with patch.dict(sys.modules, {"yesterbox_ai": mod}):
            with self.assertRaisesRegex(ValueError, "incomplete"):
                ask_date_review_json("Return JSON", "Review date")

    def test_rejects_empty_response(self):
        mod = self.fake_module(text="")
        with patch.dict(sys.modules, {"yesterbox_ai": mod}):
            with self.assertRaisesRegex(ValueError, "empty"):
                ask_date_review_json("Return JSON", "Review date")


if __name__ == "__main__":
    unittest.main()
