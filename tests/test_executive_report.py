"""Offline tests for the read-only Yesterbox executive report."""

import unittest
from contextlib import redirect_stdout
from io import StringIO

import pandas as pd

from yesterbox_executive_report import (
    build_report,
    generate_executive_insights,
    print_report,
)

CATEGORIES = [
    "Urgent & High-Priority Emails",
    "Deadline-Driven Emails",
    "Routine Updates & Check-ins",
    "Non-Urgent Informational Emails",
    "Personal & Social Emails",
    "Spam/Unimportant Emails",
]


class ExecutiveReportTests(unittest.TestCase):
    def setUp(self):
        self.df = pd.DataFrame([
            {"email_id": "m1", "subject": "Security warning"},
            {"email_id": "m2", "subject": "Please send a document"},
            {"email_id": "m3", "subject": "Newsletter"},
        ]).set_index("email_id")
        self.assessments = {
            "m1": {
                "category": CATEGORIES[0], "priority": "high",
                "needs_reply": False, "summary": "Security warning",
                "recommended_action": "Check account", "deadline": None,
            },
            "m2": {
                "category": CATEGORIES[2], "priority": "medium",
                "needs_reply": True, "summary": "Requested a document",
                "recommended_action": "Prepare a response", "deadline": "2026-11-02",
            },
        }

    def test_counts_include_failed_assessments_separately(self):
        report = build_report(self.df, self.assessments, CATEGORIES)
        self.assertEqual(report["retrieved"], 3)
        self.assertEqual(report["assessed"], 2)
        self.assertEqual(len(report["failed"]), 1)
        self.assertEqual(report["needs_reply"], 1)
        self.assertEqual(report["no_reply_recommended"], 1)
        self.assertEqual(report["deadlines_identified"], 1)

    def test_priority_not_same_as_reply_need(self):
        report = build_report(self.df, self.assessments, CATEGORIES)
        self.assertEqual(report["priority_counts"]["high"], 1)
        self.assertEqual(report["priority_counts"]["medium"], 1)
        self.assertFalse(report["attention"][0]["needs_reply"])
        self.assertTrue(report["attention"][1]["needs_reply"])

    def test_zero_categories_are_included(self):
        report = build_report(self.df, self.assessments, CATEGORIES)
        self.assertEqual(report["category_counts"][CATEGORIES[5]], 0)
        self.assertEqual(sum(report["category_counts"].values()), 2)

    def test_print_does_not_claim_failed_email_needs_no_reply(self):
        report = build_report(self.df, self.assessments, CATEGORIES)
        buffer = StringIO()
        with redirect_stdout(buffer):
            print_report(report, "2026-10-26", "2026-10-29")
        result = buffer.getvalue()
        self.assertIn("Assessment failures:", result)
        self.assertIn("review them manually", result)
        self.assertIn("Emails retrieved:", result)

    def test_insights_only_use_supplied_summary_facts(self):
        report = build_report(self.df, self.assessments, CATEGORIES)
        seen = {}

        def fake_ai(prompt, text):
            seen["prompt"] = prompt
            seen["text"] = text
            return "Two emails assessed, one reply suggested."

        output = generate_executive_insights(report, fake_ai)
        self.assertEqual(output, "Two emails assessed, one reply suggested.")
        self.assertNotIn("Newsletter", seen["text"])
        self.assertIn("needs_reply", seen["text"])


if __name__ == "__main__":
    unittest.main()
