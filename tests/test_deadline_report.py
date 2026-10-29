"""Offline tests: no Gmail or OpenAI calls."""

import ast
import json
from pathlib import Path
import unittest
from contextlib import redirect_stdout
from datetime import date
from io import StringIO

import pandas as pd

from yesterbox_deadline_report import (
    build_deadline_report,
    classify_extracted_date,
    date_position,
    print_deadline_report,
    validate_date_review,
)


class DeadlineReportTests(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 10, 29)
        self.df = pd.DataFrame([
            {"email_id": "m1", "subject": "Document needed by Tuesday", "sender": "Person <p@example.com>",
             "main_recipient": "Owner <owner@example.com>", "body": "Please submit your document by October 28."},
            {"email_id": "m2", "subject": "Meeting details", "sender": "Person <p@example.com>",
             "main_recipient": "Owner <owner@example.com>", "body": "Our meeting is scheduled for October 29."},
            {"email_id": "m3", "subject": "Forwarded request", "sender": "Person <p@example.com>",
             "main_recipient": "Owner <owner@example.com>", "body": "Forwarding: Barb must call Alex by November 2."},
            {"email_id": "m4", "subject": "No extracted date", "sender": "News <n@example.com>",
             "main_recipient": "Owner <owner@example.com>", "body": "Welcome to the newsletter."},
        ]).set_index("email_id")
        self.assessments = {
            "m1": {"deadline": "2026-10-28"},
            "m2": {"deadline": "2026-10-29"},
            "m3": {"deadline": "2026-11-02"},
            "m4": {"deadline": None},
        }

    def response(self, date_str, kind, owner, action, evidence, required=True):
        return json.dumps({
            "date": date_str, "date_type": kind, "action_owner": owner,
            "requires_action": required, "action": action, "evidence": evidence,
        })

    def fake_ai(self, prompt, text):
        if "Document needed by Tuesday" in text:
            return self.response("2026-10-28", "action_deadline", "mailbox_owner",
                                 "Review whether document was submitted", "submit your document by October 28")
        if "Meeting details" in text:
            return self.response("2026-10-29", "scheduled_event", "mailbox_owner",
                                 "Check the meeting time", "meeting is scheduled for October 29", False)
        return self.response("2026-11-02", "action_deadline", "someone_else",
                             "Barb should check the request", "Barb must call Alex by November 2")

    def test_counts_and_owner_perspective(self):
        report = build_deadline_report(self.df, self.assessments, "owner@example.com", self.fake_ai, self.today)
        self.assertEqual(report["candidates"], 3)
        self.assertEqual(report["personal_action_deadlines_ai"], 1)
        self.assertEqual(report["manual_review"], 0)
        by_id = {x["message_id"]: x for x in report["items"]}
        self.assertEqual(by_id["m3"]["action_owner"], "someone_else")
        self.assertEqual(by_id["m2"]["date_type"], "scheduled_event")

    def test_past_action_deadline_not_claimed_incomplete(self):
        report = build_deadline_report(self.df, self.assessments, "owner@example.com", self.fake_ai, self.today)
        out = StringIO()
        with redirect_stdout(out):
            print_deadline_report(report)
        output = out.getvalue()
        self.assertIn("PAST ACTION DUE DATE — completion NOT verified", output)
        self.assertIn("A past due date does not establish", output)
        self.assertNotIn("OVERDUE TASK", output)

    def test_event_today_not_past_deadline(self):
        report = build_deadline_report(self.df, self.assessments, "owner@example.com", self.fake_ai, self.today)
        meeting = next(item for item in report["items"] if item["message_id"] == "m2")
        self.assertEqual(meeting["date_position"], "today")
        self.assertEqual(meeting["date_type"], "scheduled_event")

    def test_date_positions(self):
        self.assertEqual(date_position("2026-10-28", self.today), "past")
        self.assertEqual(date_position("2026-10-29", self.today), "today")
        self.assertEqual(date_position("2026-11-02", self.today), "upcoming")

    def test_invalid_evidence_is_rejected(self):
        payload = json.loads(self.response("2026-10-28", "action_deadline", "mailbox_owner", "Send", "This never appears"))
        with self.assertRaisesRegex(ValueError, "Evidence excerpt"):
            validate_date_review(payload, "2026-10-28", "Subject: Hello\nBody: Please submit by Oct 28")

    def test_wrong_extracted_date_is_rejected(self):
        payload = json.loads(self.response("2026-10-30", "action_deadline", "mailbox_owner", "Send", "submit"))
        with self.assertRaisesRegex(ValueError, "changed"):
            validate_date_review(payload, "2026-10-28", "submit it")

    def test_invalid_model_json_is_manual_review(self):
        report = build_deadline_report(self.df, self.assessments, "owner@example.com", lambda *_: "NOT JSON", self.today)
        self.assertEqual(report["manual_review"], 3)
        self.assertTrue(all(item["date_type"] == "manual_review" for item in report["items"]))

    def test_model_cannot_invent_action_without_evidence(self):
        payload = json.loads(self.response("2026-10-29", "action_deadline", "mailbox_owner", "Pay bill", None))
        with self.assertRaisesRegex(ValueError, "requires action and email evidence"):
            validate_date_review(payload, "2026-10-29", "No due dates here")

    def test_skips_messages_without_extracted_dates(self):
        report = build_deadline_report(self.df.iloc[3:], self.assessments, "owner@example.com", self.fake_ai, self.today)
        self.assertEqual(report["candidates"], 0)
        self.assertEqual(report["personal_action_deadlines_ai"], 0)

    def test_new_report_has_no_direct_gmail_send_or_draft_create(self):
        script = Path(__file__).resolve().parents[1] / "yesterbox_deadline_report.py"
        tree = ast.parse(script.read_text(encoding="utf-8"))
        # General OpenAI API requests also use .create(). Only flag Gmail
        # drafts.create(), along with direct sending methods.
        calls = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            attr = node.func.attr
            if attr in {"send", "sendmail", "send_message"}:
                calls.append(ast.unparse(node.func))
            elif attr == "create" and ".drafts()" in ast.unparse(node.func.value):
                calls.append(ast.unparse(node.func))
        self.assertEqual(calls, [])

    def test_classifier_receives_mailbox_owner_context(self):
        seen = {}
        def ai(prompt, text):
            seen["text"] = text
            return self.response("2026-10-28", "action_deadline", "mailbox_owner",
                                 "Review whether document was submitted", "submit your document by October 28")
        result = classify_extracted_date(self.df.loc["m1"], self.assessments["m1"], "owner@example.com", ai)
        self.assertEqual(result["action_owner"], "mailbox_owner")
        self.assertIn("Mailbox owner email: owner@example.com", seen["text"])


if __name__ == "__main__":
    unittest.main()
