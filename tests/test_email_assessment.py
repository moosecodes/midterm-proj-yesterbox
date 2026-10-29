"""Offline Yesterbox email assessment validation tests.

Only the validation/assessment function definitions are loaded from the source.
No project modules are imported, so Gmail OAuth and OpenAI never run.
"""

import ast
from datetime import date
import json
from pathlib import Path
import re
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
FILE = ROOT / "email_assessment.py"
CATEGORIES = [
    "Urgent & High-Priority Emails",
    "Deadline-Driven Emails",
    "Routine Updates & Check-ins",
    "Non-Urgent Informational Emails",
    "Personal & Social Emails",
    "Spam/Unimportant Emails",
]


def load_under_test(client=None):
    """Extract functions without importing Gmail/OpenAI at module import time."""
    tree = ast.parse(FILE.read_text(encoding="utf-8"), filename=str(FILE))
    names = {"validate_assessment", "assess_email"}
    functions = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in names
    ]
    assert len(functions) == len(names), "Expected validation and assessment functions"
    funcs = ast.fix_missing_locations(ast.Module(body=functions, type_ignores=[]))
    namespace = {
        "CATEGORIES": CATEGORIES,
        "PRIORITIES": {"high", "medium", "low"},
        "REQUIRED_FIELDS": frozenset({
            "category", "priority", "needs_reply", "summary",
            "recommended_action", "deadline",
        }),
        "json": json,
        "re": re,
        "date": date,
        "MODEL": "offline-test-model",
        "email_context": lambda row: "mock email body",
        "client": client,
    }
    exec(compile(funcs, str(FILE), "exec"), namespace)
    return namespace


def example(**changes):
    result = {
        "category": "Routine Updates & Check-ins",
        "priority": "medium",
        "needs_reply": True,
        "summary": "The sender asks for a project update.",
        "recommended_action": "Reply with a project status update.",
        "deadline": None,
    }
    result.update(changes)
    return result


class EmailAssessmentValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.validate = staticmethod(load_under_test()["validate_assessment"])

    def assert_invalid(self, result):
        with self.assertRaises(ValueError):
            self.validate(result)

    def test_valid_no_deadline(self):
        data = example()
        self.assertIs(self.validate(data), data)

    def test_valid_leap_day(self):
        self.assertEqual(
            self.validate(example(deadline="2028-02-29"))["deadline"],
            "2028-02-29"
        )

    def test_rejects_impossible_calendar_date(self):
        self.assert_invalid(example(deadline="2026-02-30"))

    def test_rejects_non_leap_february_29(self):
        self.assert_invalid(example(deadline="2026-02-29"))

    def test_rejects_bad_deadline_format(self):
        for deadline in ("2026-2-3", "2026/10/29", "tomorrow", "2026-10-29T12:00:00"):
            with self.subTest(deadline=deadline):
                self.assert_invalid(example(deadline=deadline))

    def test_rejects_wrong_deadline_type(self):
        self.assert_invalid(example(deadline=20261029))

    def test_rejects_json_null_or_list(self):
        for value in (None, [], [example()]):
            with self.subTest(value=value):
                self.assert_invalid(value)

    def test_rejects_missing_field(self):
        data = example()
        del data["needs_reply"]
        self.assert_invalid(data)

    def test_rejects_extra_field(self):
        self.assert_invalid(example(unexpected="ignored"))

    def test_rejects_wrong_category(self):
        self.assert_invalid(example(category="Miscellaneous"))

    def test_rejects_non_string_category(self):
        self.assert_invalid(example(category=["Urgent & High-Priority Emails"]))

    def test_rejects_wrong_priority(self):
        self.assert_invalid(example(priority="extreme"))

    def test_rejects_non_string_priority(self):
        self.assert_invalid(example(priority=["high"]))

    def test_rejects_non_boolean_reply_flag(self):
        for needs_reply in ("true", 1, None):
            with self.subTest(value=needs_reply):
                self.assert_invalid(example(needs_reply=needs_reply))

    def test_rejects_empty_text_fields(self):
        for field in ("summary", "recommended_action"):
            for value in ("", "   ", None, 42):
                with self.subTest(field=field, value=value):
                    self.assert_invalid(example(**{field: value}))

    @staticmethod
    def assess_raw(raw):
        response = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=raw))]
        )
        client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(
                create=Mock(return_value=response)
            ))
        )
        return load_under_test(client)["assess_email"]({"subject": "offline test"})

    def test_rejects_invalid_json_from_model(self):
        with self.assertRaisesRegex(ValueError, "invalid assessment JSON"):
            self.assess_raw("{broken JSON")

    def test_rejects_model_json_null(self):
        with self.assertRaisesRegex(ValueError, "JSON object"):
            self.assess_raw("null")

    def test_accepts_valid_model_json(self):
        self.assertEqual(self.assess_raw(json.dumps(example())), example())


if __name__ == "__main__":
    unittest.main()
