"""Offline tests for privacy, invalidation, validation, and assessment reuse.

Loads selected source definitions without importing Gmail or OpenAI clients.
"""

import ast
from contextlib import redirect_stdout
from datetime import date
import io
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
CATEGORIES = [
    "Urgent & High-Priority Emails", "Deadline-Driven Emails",
    "Routine Updates & Check-ins", "Non-Urgent Informational Emails",
    "Personal & Social Emails", "Spam/Unimportant Emails",
]


def load_validation():
    path = ROOT / "email_assessment.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
              and n.name == "validate_assessment")
    ns = {
        "CATEGORIES": CATEGORIES,
        "PRIORITIES": {"high", "medium", "low"},
        "REQUIRED_FIELDS": frozenset((
            "category", "priority", "needs_reply", "summary",
            "recommended_action", "deadline")),
        "re": re, "date": date,
    }
    exec(compile(ast.fix_missing_locations(ast.Module(body=[fn], type_ignores=[])),
                 str(path), "exec"), ns)
    return ns["validate_assessment"]


def load_cache(validator):
    path = ROOT / "assessment_cache.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    tree.body = [n for n in tree.body
                 if not (isinstance(n, ast.ImportFrom)
                         and n.module == "email_assessment")]
    ns = {"__file__": str(path), "validate_assessment": validator}
    exec(compile(ast.fix_missing_locations(tree), str(path), "exec"), ns)
    return ns


def example_assessment():
    return {
        "category": "Routine Updates & Check-ins", "priority": "medium",
        "needs_reply": True, "summary": "A status update was requested.",
        "recommended_action": "Reply with an update.", "deadline": None,
    }


def email_row():
    return {
        "sender": "Sender <s@example.org>", "main_recipient": "owner@example.org",
        "subject": "Update please", "body": "UNIQUE_SECRET_RAW_BODY_81542",
        "date_received": "10/29/2026", "gmail_thread_id": "thread-1",
    }


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.validate = load_validation()
        self.ns = load_cache(self.validate)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "private" / "assessments.sqlite3"

    def cache(self, **kwargs):
        return self.ns["AssessmentCache"](
            "owner@example.org", path=self.path, day="2026-10-29", **kwargs)

    def test_miss_store_hit(self):
        c = self.cache()
        row = email_row()
        self.assertIsNone(c.get("m1", row))
        c.put("m1", row, example_assessment())
        self.assertEqual(c.get("m1", row), example_assessment())
        c.close()

    def test_persistent_second_instance_reuses_cache(self):
        c = self.cache()
        c.put("m1", email_row(), example_assessment())
        c.close()
        other = self.cache()
        self.assertEqual(other.get("m1", email_row()), example_assessment())
        other.close()

    def test_change_in_body_invalidates(self):
        c = self.cache()
        c.put("m1", email_row(), example_assessment())
        altered = email_row()
        altered["body"] += " changed"
        self.assertIsNone(c.get("m1", altered))
        c.close()

    def test_change_in_message_id_invalidates(self):
        c = self.cache()
        c.put("m1", email_row(), example_assessment())
        self.assertIsNone(c.get("m2", email_row()))
        c.close()

    def test_other_account_cannot_share_assessment(self):
        c = self.cache()
        c.put("m1", email_row(), example_assessment())
        c.close()
        other = self.ns["AssessmentCache"](
            "another@example.org", path=self.path, day="2026-10-29")
        self.assertIsNone(other.get("m1", email_row()))
        other.close()

    def test_new_day_reassesses_relative_dates(self):
        c = self.cache()
        c.put("m1", email_row(), example_assessment())
        c.close()
        tomorrow = self.ns["AssessmentCache"](
            "owner@example.org", path=self.path, day="2026-10-30")
        self.assertIsNone(tomorrow.get("m1", email_row()))
        tomorrow.close()

    def test_new_model_and_prompt_version_invalidate(self):
        key = self.ns["assessment_cache_key"]
        args = ("m1", email_row(), "owner@example.org", "gpt-4o-mini")
        self.assertNotEqual(key(*args, day="2026-10-29", version="v1"),
                            key(*args, day="2026-10-29", version="v2"))
        c = self.cache()
        c.put("m1", email_row(), example_assessment())
        c.close()
        changed = self.ns["AssessmentCache"](
            "owner@example.org", path=self.path, day="2026-10-29", model="new-model")
        self.assertIsNone(changed.get("m1", email_row()))
        changed.close()

    def test_corrupt_payload_not_reused(self):
        c = self.cache()
        c.put("m1", email_row(), example_assessment())
        key = c._key("m1", email_row())
        with c.db:
            c.db.execute("UPDATE assessments SET payload = ? WHERE cache_key = ?",
                         ('{"needs_reply": true}', key))
        self.assertIsNone(c.get("m1", email_row()))
        self.assertIsNone(c.db.execute(
            "SELECT payload FROM assessments WHERE cache_key = ?", (key,)).fetchone())
        c.close()

    def test_invalid_assessments_rejected_before_cache(self):
        c = self.cache()
        payload = example_assessment()
        payload["deadline"] = "2026-02-30"
        with self.assertRaises(ValueError):
            c.put("m1", email_row(), payload)
        self.assertIsNone(c.get("m1", email_row()))
        c.close()

    def test_database_does_not_store_original_body(self):
        c = self.cache()
        row = email_row()
        c.put("m1", row, example_assessment())
        c.close()
        self.assertNotIn(row["body"].encode(), self.path.read_bytes())
        if os.name == "posix":
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.path.parent.stat().st_mode & 0o777, 0o700)

    def test_assess_inbox_reuses_cache_and_does_not_recall_model(self):
        tree = ast.parse((ROOT / "inbox_assessment.py").read_text(encoding="utf-8"))
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                  and n.name == "assess_inbox")
        cache_cls = self.ns["AssessmentCache"]
        cache_path = self.path
        def factory(mailbox, **kwargs):
            return cache_cls(mailbox, path=cache_path, day="2026-10-29", **kwargs)
        model = Mock(return_value=example_assessment())
        ns = {
            "AssessmentCache": factory,
            "profile": {"emailAddress": "owner@example.org"},
            "MODEL": "gpt-4o-mini",
            "assess_email": model,
        }
        exec(compile(ast.fix_missing_locations(ast.Module(body=[fn], type_ignores=[])),
                     str(ROOT / "inbox_assessment.py"), "exec"), ns)
        def row_iter():
            return iter([("m1", email_row())])
        dataframe = Mock()
        dataframe.__len__ = Mock(return_value=1)
        dataframe.iterrows = row_iter
        # Explicitly test standalone CLI mode: other suites may configure the
        # process for multi-user mode, where legacy caching must be disabled.
        with patch.dict(os.environ, {
            "YESTERBOX_MULTIUSER": "0",
            "YESTERBOX_DISABLE_CACHE": "0",
        }):
            with redirect_stdout(io.StringIO()) as out:
                first = ns["assess_inbox"](
                    dataframe, mailbox_email="owner@example.org"
                )
                second = ns["assess_inbox"](
                    dataframe, mailbox_email="owner@example.org"
                )
        self.assertEqual(first, second)
        self.assertEqual(model.call_count, 1)
        self.assertIn("1 reused, 0 assessed live", out.getvalue())

    def test_multiuser_mode_never_opens_existing_unowned_cache(self):
        # Old cache entries may contain private assessment summaries but lack
        # an owner column. They must never be read in multi-user mode.
        row = email_row()
        c = self.cache()
        c.put("m1", row, example_assessment())
        c.close()
        before = self.path.read_bytes()

        tree = ast.parse((ROOT / "inbox_assessment.py").read_text(encoding="utf-8"))
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                  and n.name == "assess_inbox")
        model = Mock(return_value=example_assessment())
        cache_factory = Mock(side_effect=AssertionError("Legacy cache opened"))
        ns = {
            "AssessmentCache": cache_factory,
            "MODEL": "gpt-4o-mini",
            "assess_email": model,
        }
        exec(compile(ast.fix_missing_locations(ast.Module(body=[fn], type_ignores=[])),
                     str(ROOT / "inbox_assessment.py"), "exec"), ns)
        df = Mock()
        df.__len__ = Mock(return_value=1)
        df.iterrows = lambda: iter([("m1", row)])

        with patch.dict(os.environ, {"YESTERBOX_MULTIUSER": "1", "YESTERBOX_DISABLE_CACHE": "0"}):
            with redirect_stdout(io.StringIO()):
                assert ns["assess_inbox"](df, mailbox_email="owner@example.org") == {"m1": example_assessment()}
                assert ns["assess_inbox"](df, mailbox_email="owner@example.org") == {"m1": example_assessment()}

        cache_factory.assert_not_called()
        self.assertEqual(model.call_count, 2)
        self.assertEqual(self.path.read_bytes(), before)

    def test_multiuser_mode_never_creates_unowned_cache(self):
        tree = ast.parse((ROOT / "inbox_assessment.py").read_text(encoding="utf-8"))
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                  and n.name == "assess_inbox")
        cache_factory = Mock(side_effect=AssertionError("Legacy cache opened"))
        model = Mock(return_value=example_assessment())
        ns = {"AssessmentCache": cache_factory, "MODEL": "gpt-4o-mini", "assess_email": model}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[fn], type_ignores=[])),
                     str(ROOT / "inbox_assessment.py"), "exec"), ns)
        df = Mock()
        df.__len__ = Mock(return_value=1)
        df.iterrows = lambda: iter([("m1", email_row())])
        with patch.dict(os.environ, {"YESTERBOX_MULTIUSER": "1", "YESTERBOX_DISABLE_CACHE": "0"}):
            with redirect_stdout(io.StringIO()):
                ns["assess_inbox"](df, mailbox_email="owner@example.org")
        cache_factory.assert_not_called()
        model.assert_called_once()
        self.assertFalse(self.path.exists())

    def test_disable_cache_forces_live_assessment(self):
        tree = ast.parse((ROOT / "inbox_assessment.py").read_text(encoding="utf-8"))
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                  and n.name == "assess_inbox")
        model = Mock(return_value=example_assessment())
        cache_factory = Mock()
        ns = {"AssessmentCache": cache_factory,
              "profile": {"emailAddress": "owner@example.org"},
              "MODEL": "gpt-4o-mini", "assess_email": model}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[fn], type_ignores=[])),
                     str(ROOT / "inbox_assessment.py"), "exec"), ns)
        df = Mock()
        df.__len__ = Mock(return_value=1)
        df.iterrows = lambda: iter([("m1", email_row())])
        with patch.dict(os.environ, {"YESTERBOX_DISABLE_CACHE": "1"}):
            with redirect_stdout(io.StringIO()):
                ns["assess_inbox"](df)
        cache_factory.assert_not_called()
        model.assert_called_once()


if __name__ == "__main__":
    unittest.main()
