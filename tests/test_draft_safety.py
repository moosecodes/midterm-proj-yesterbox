"""Offline regression tests for Yesterbox Gmail draft creation.

Run from the project root:
    python -m unittest discover -s tests -p 'test_*.py' -v

This module parses source code without importing application modules, so it
never starts OAuth, contacts Gmail/OpenAI, or changes your inbox.
"""

import ast
import base64
from contextlib import redirect_stdout
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
import io
from pathlib import Path
import unittest
from unittest.mock import Mock


ROOT = Path(__file__).resolve().parents[1]
ACTIVE_MODULES = (
    "gmail_auth.py",
    "gmail_fetch.py",
    "email_assessment.py",
    "yesterbox_ai.py",
    "gmail_drafts.py",
    "draft_grounding.py",
    "yesterbox_batch_review.py",
    "yesterbox_batch_preview.py",
    "yesterbox.py",
)


def load_function(filename, function_name, globals_dict):
    """Extract exactly one function; do not import application side effects."""
    path = ROOT / filename
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    matches = [
        node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == function_name
    ]
    if len(matches) != 1:
        raise AssertionError(f"Expected one {function_name}() in {filename}")
    module = ast.fix_missing_locations(ast.Module(body=matches, type_ignores=[]))
    namespace = dict(globals_dict)
    exec(compile(module, str(path), "exec"), namespace)
    return namespace[function_name]


class FakeGmailDrafts:
    """Only the draft-create route exists; sending is not implemented."""

    def __init__(self):
        self.calls = []

    def users(self):
        return self

    def drafts(self):
        return self

    def create(self, *, userId, body):
        self.calls.append((userId, body))
        return Mock(execute=Mock(return_value={"id": "draft-test-123"}))


class DraftSafetyTests(unittest.TestCase):
    def test_active_modules_have_no_direct_send_calls(self):
        forbidden = {"send", "sendmail", "send_message"}
        for filename in ACTIVE_MODULES:
            with self.subTest(module=filename):
                path = ROOT / filename
                self.assertTrue(path.exists(), f"Missing module: {filename}")
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
                violations = [
                    node.lineno
                    for node in ast.walk(tree)
                    if isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in forbidden
                ]
                self.assertEqual(violations, [], f"Possible send call: {filename}:{violations}")

    def test_single_draft_uses_create_and_keeps_reply_headers(self):
        fake_service = FakeGmailDrafts()
        save_draft = load_function(
            "gmail_drafts.py", "save_draft",
            {"base64": base64, "EmailMessage": EmailMessage},
        )
        candidate = {
            "reply_to": "sender@example.org",
            "subject": "Project status",
            "message_id": "<original-123@example.org>",
            "references": "<earlier-1@example.org>",
            "thread_id": "thread-987",
        }
        result = save_draft(candidate, "Thank you, I'll review it.", "owner@example.org", gmail_service=fake_service)
        self.assertEqual(result["id"], "draft-test-123")
        self.assertEqual(len(fake_service.calls), 1)
        user_id, body = fake_service.calls[0]
        self.assertEqual(user_id, "me")
        self.assertEqual(body["message"]["threadId"], "thread-987")
        raw = base64.urlsafe_b64decode(body["message"]["raw"] + "===")
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        self.assertEqual(msg["To"], "sender@example.org")
        self.assertEqual(msg["From"], "owner@example.org")
        self.assertEqual(msg["Subject"], "Re: Project status")
        self.assertEqual(msg["In-Reply-To"], "<original-123@example.org>")
        self.assertIn("<original-123@example.org>", msg["References"])
        self.assertIn("Thank you", msg.get_content())

    @staticmethod
    def review_function(answers, safe=True):
        saver = Mock(return_value={"id": "draft-test-456"})
        safety = Mock(return_value=safe)
        inputs = iter(answers)
        review = load_function(
            "yesterbox_batch_review.py", "review_proposal",
            {
                "ask": lambda _prompt: next(inputs),
                "write_replacement": Mock(return_value="Manual reply"),
                "still_safe_to_draft": safety,
                "save_draft": saver,
            },
        )
        candidate = {
            "subject": "Project status",
            "reply_to": "sender@example.org",
            "assessment": {
                "priority": "medium",
                "summary": "A progress update is requested.",
                "recommended_action": "Reply with an update.",
            },
        }
        with redirect_stdout(io.StringIO()):
            result = review(1, 1, candidate, "AI reply", "owner@example.org")
        return result, saver, safety

    def test_batch_skip_never_saves(self):
        result, saver, safety = self.review_function(["SKIP"])
        self.assertEqual(result, "skipped")
        saver.assert_not_called()
        safety.assert_not_called()

    def test_batch_requires_explicit_confirm(self):
        result, saver, safety = self.review_function(["SAVE", "NO"])
        self.assertEqual(result, "skipped")
        saver.assert_not_called()
        safety.assert_not_called()

    def test_batch_blocks_when_thread_is_unsafe(self):
        result, saver, safety = self.review_function(["SAVE", "CONFIRM"], safe=False)
        self.assertEqual(result, "skipped")
        safety.assert_called_once()
        saver.assert_not_called()

    def test_batch_saves_once_after_confirmation(self):
        result, saver, safety = self.review_function(["SAVE", "CONFIRM"], safe=True)
        self.assertEqual(result, "saved")
        safety.assert_called_once()
        saver.assert_called_once()


if __name__ == "__main__":
    unittest.main()
