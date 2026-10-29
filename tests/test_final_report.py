"""Offline tests for Phase C, Step 3; no Gmail or OpenAI access."""
import ast
import json
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import unittest

import pandas as pd

from yesterbox_final_report import (
    build_final_report,
    canonical_subject,
    consolidate_date_events,
    generate_optional_ai_narrative,
    print_final_report,
)

CATEGORIES = [
    "Urgent & High-Priority Emails",
    "Deadline-Driven Emails",
    "Routine Updates & Check-ins",
    "Non-Urgent Informational Emails",
    "Personal & Social Emails",
    "Spam/Unimportant Emails",
]


def record(mid, subject, date="2026-11-02", kind="scheduled_event",
           owner="someone_else", evidence="Meeting on November 2", required=False,
           position="upcoming", action="Check the meeting date"):
    return {
        "message_id": mid, "subject": subject, "candidate_date": date,
        "date_position": position, "date_type": kind, "action_owner": owner,
        "requires_action": required, "action": action,
        "evidence": evidence, "review_error": None,
    }


class FinalReportTests(unittest.TestCase):
    def setUp(self):
        self.df = pd.DataFrame([
            {"email_id": "m1", "subject": "Security alert", "sender": "Google <no-reply@google.com>",
             "main_recipient": "Owner <owner@example.com>", "body": "New sign-in"},
            {"email_id": "m2", "subject": "Project meeting", "sender": "Alex <alex@example.com>",
             "main_recipient": "Owner <owner@example.com>", "body": "Please confirm receipt"},
            {"email_id": "m3", "subject": "Fw: Regarding Medicaid", "sender": "Vanessa <v@example.com>",
             "main_recipient": "Barb <barb@example.com>", "body": "Meeting on November 2"},
            {"email_id": "m4", "subject": "Re: Regarding Medicaid", "sender": "Barb <barb@example.com>",
             "main_recipient": "Owner <owner@example.com>", "body": "Meeting on November 2"},
            {"email_id": "m5", "subject": "Newsletter", "sender": "News <news@example.com>",
             "main_recipient": "Owner <owner@example.com>", "body": "Newsletter"},
        ]).set_index("email_id")
        self.assessments = {
            "m1": {"category": CATEGORIES[0], "priority": "high", "needs_reply": False,
                   "summary": "New sign-in", "recommended_action": "Check the account", "deadline": None},
            "m2": {"category": CATEGORIES[2], "priority": "medium", "needs_reply": True,
                   "summary": "Asks for confirmation", "recommended_action": "Confirm receipt", "deadline": None},
            "m3": {"category": CATEGORIES[1], "priority": "high", "needs_reply": True,
                   "summary": "Forwarded meeting", "recommended_action": "Reply to Barb and promise to call owner", "deadline": "2026-11-02"},
            "m4": {"category": CATEGORIES[1], "priority": "high", "needs_reply": False,
                   "summary": "Meeting update", "recommended_action": "Check meeting", "deadline": "2026-11-02"},
        }
        self.date_report = {
            "candidates": 2,
            "items": [
                record("m3", "Fw: Regarding Medicaid", owner="someone_else"),
                record("m4", "Re: Regarding Medicaid", owner="mailbox_owner"),
            ],
        }

    def build(self, date_report=None):
        return build_final_report(
            self.df, self.assessments,
            date_report if date_report is not None else self.date_report,
            CATEGORIES, "owner@example.com",
        )

    def test_canonical_subject_removes_multiple_markers(self):
        self.assertEqual(canonical_subject("Re: Fwd:  Regarding Medicaid"), "regarding medicaid")

    def test_duplicate_meeting_evidence_merged(self):
        result = consolidate_date_events(self.date_report["items"])
        self.assertEqual(len(result), 1)
        self.assertEqual(set(result[0]["source_message_ids"]), {"m3", "m4"})

    def test_conflicting_owners_marked_unclear(self):
        result = consolidate_date_events(self.date_report["items"])
        self.assertEqual(result[0]["action_owner"], "unclear")
        self.assertTrue(result[0]["owner_conflict"])

    def test_same_date_different_subjects_not_combined(self):
        result = consolidate_date_events([
            record("a", "Project shutdown", date="2026-11-28"),
            record("b", "Subscription billing", date="2026-11-28"),
        ])
        self.assertEqual(len(result), 2)

    def test_same_subject_date_but_different_evidence_not_combined(self):
        result = consolidate_date_events([
            record("a", "Meeting", evidence="Morning meeting on Nov 2"),
            record("b", "Re: Meeting", evidence="Afternoon meeting on Nov 2"),
        ])
        self.assertEqual(len(result), 2)

    def test_uncertain_date_mentions_never_merge(self):
        result = consolidate_date_events([
            record("a", "Meeting", kind="uncertain"),
            record("b", "Re: Meeting", kind="uncertain"),
        ])
        self.assertEqual(len(result), 2)

    def test_personal_action_deadline_only_if_owner_clear(self):
        date_report = {"candidates": 3, "items": [
            record("a", "Send form", kind="action_deadline", owner="mailbox_owner",
                   required=True, evidence="Submit by October 28", date="2026-10-28", position="past"),
            record("b", "Someone else's form", kind="action_deadline", owner="someone_else",
                   required=True, evidence="Submit by Nov 2"),
            record("c", "Unknown task", kind="action_deadline", owner="unclear",
                   required=True, evidence="submit by Nov 2"),
        ]}
        result = self.build(date_report)
        self.assertEqual(len(result["personal_deadlines"]), 1)
        self.assertEqual(result["personal_deadlines"][0]["subject"], "Send form")

    def test_priority_is_not_the_same_as_reply_requirement(self):
        result = self.build()
        self.assertEqual(result["executive"]["priority_counts"]["high"], 3)
        self.assertEqual(result["executive"]["needs_reply"], 2)
        security = next(d for d in result["priority_reviews"] if d["subject"] == "Security alert")
        self.assertFalse(security["needs_reply"])

    def test_forwarded_reply_requires_manual_perspective_check(self):
        result = self.build()
        forwarded = next(d for d in result["reply_reviews"] if d["subject"].startswith("Fw:"))
        self.assertTrue(forwarded["needs_recipient_review"])
        out = StringIO()
        with redirect_stdout(out):
            print_final_report(result, "2026-10-26", "2026-10-29")
        self.assertIn("verify recipient and action owner", out.getvalue())
        self.assertNotIn("promise to call owner", out.getvalue())

    def test_failed_assessment_is_reported_separately(self):
        result = self.build()
        self.assertEqual(len(result["assessment_failures"]), 1)
        out = StringIO()
        with redirect_stdout(out):
            print_final_report(result, "2026-10-26", "2026-10-29")
        self.assertIn("Manually review 1 messages", out.getvalue())

    def test_past_date_does_not_claim_task_unfinished(self):
        date_report = {"candidates": 1, "items": [
            record("a", "Submit form", date="2026-10-28", kind="action_deadline",
                   owner="mailbox_owner", required=True, position="past", evidence="by October 28"),
        ]}
        result = self.build(date_report)
        out = StringIO()
        with redirect_stdout(out):
            print_final_report(result, "2026-10-26", "2026-10-29")
        self.assertIn("completion status is UNKNOWN", out.getvalue())
        self.assertNotIn("OVERDUE TASK", out.getvalue())

    def test_optional_ai_narrative_contains_aggregate_not_body(self):
        result = self.build()
        seen = {}
        def fake_ai(prompt, content):
            seen.update(json.loads(content))
            return "Review 3 high-priority emails and two replies."
        self.assertIn("Review", generate_optional_ai_narrative(result, fake_ai))
        self.assertEqual(seen["high_priority"], 3)
        self.assertNotIn("body", seen)
        self.assertEqual(seen["owner_conflict_count"], 1)

    def test_new_report_contains_no_gmail_write_calls(self):
        script = Path(__file__).resolve().parents[1] / "yesterbox_final_report.py"
        tree = ast.parse(script.read_text(encoding="utf-8"))
        calls = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            method = node.func.attr
            if method in {"send", "sendmail", "send_message"}:
                calls.append(ast.unparse(node.func))
            if method == "create" and ".drafts()" in ast.unparse(node.func.value):
                calls.append(ast.unparse(node.func))
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
