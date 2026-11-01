"""Offline tests for the rule-based draft grounding check (Phase D, Step 1).

Uses only fictional text. No Gmail, OpenAI, network, or credentials.
"""

import ast
from contextlib import redirect_stdout
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import draft_grounding as dg  # noqa: E402  (pure module, safe to import)

REQUESTS_EMAIL = (
    "Hi, please acknowledge the updated project requirements by Friday. "
    "Thanks."
)


def codes(original, reply):
    return {f["code"] for f in dg.check_draft_grounding(original, reply)}


class ReceiptTests(unittest.TestCase):
    def test_flags_the_original_bad_draft(self):
        reply = (
            "I acknowledge receipt of the updated project requirements. "
            "Thank you for sending them over."
        )
        found = codes(REQUESTS_EMAIL, reply)
        self.assertIn("RECEIPT_OF_ITEM", found)
        self.assertIn("THANKS_FOR_SENDING", found)

    def test_safe_wording_is_not_flagged(self):
        reply = "I confirm I received your email regarding the updated project requirements."
        self.assertEqual(dg.check_draft_grounding(REQUESTS_EMAIL, reply), [])

    def test_receiving_meeting_details_in_body_is_not_flagged(self):
        original = "The meeting is at 5 p.m. Friday. Please confirm you received these details."
        reply = "I confirm that I received the meeting details for Friday at 5 p.m."
        self.assertEqual(dg.check_draft_grounding(original, reply), [])

    def test_thanks_for_sending_your_email_is_ok(self):
        self.assertEqual(
            dg.check_draft_grounding(REQUESTS_EMAIL, "Thank you for sending your email."), []
        )

    def test_received_attached_file_flagged(self):
        self.assertIn("RECEIPT_OF_ITEM", codes("Please see my note.", "I received the attached file."))


class CompletedActionAndAttachmentTests(unittest.TestCase):
    def test_completed_work_flagged(self):
        for text in ("I have reviewed the contract.", "I've already submitted the form.",
                     "We completed the update."):
            with self.subTest(text=text):
                self.assertIn("COMPLETED_ACTION", codes("Please advise.", text))

    def test_read_your_email_is_not_completed_action(self):
        self.assertNotIn("COMPLETED_ACTION", codes("Hi.", "I read your email and will not reply further."))
        self.assertNotIn("COMPLETED_ACTION", codes("Hi.", "I reviewed your message."))

    def test_attachment_claims_flagged(self):
        for text in ("I have attached the report.", "Please find attached the notes.",
                     "See the attachment for details.", "Attached is the file."):
            with self.subTest(text=text):
                self.assertIn("ATTACHMENT_CLAIM", codes("Hi.", text))


class CommitmentTests(unittest.TestCase):
    def test_commitments_flagged_including_curly_apostrophe(self):
        for text in ("I will review it today.", "I'll send it over.",
                     "I’ll call you.", "We can attend."):
            with self.subTest(text=text):
                self.assertIn("COMMITMENT", codes("Hi.", text))

    def test_plain_acknowledgment_has_no_flags(self):
        self.assertEqual(
            dg.check_draft_grounding("Please confirm receipt.", "Thank you. I confirm I received your email."),
            [],
        )


class SpecificsTests(unittest.TestCase):
    def test_invented_time_date_weekday_amount_flagged(self):
        original = "Let's talk soon."
        for text in ("Let's meet at 3 pm.", "I am free Tuesday.", "How about Nov 5?",
                     "Is 11/5 ok?", "I can pay $250."):
            with self.subTest(text=text):
                self.assertIn("UNSUPPORTED_SPECIFIC", codes(original, text))

    def test_specifics_present_in_original_are_not_flagged(self):
        original = "Meet Friday, November 2 at 5:00 PM. Fee is $1,250."
        reply = "Friday Nov 2 at 5 p.m. works to discuss the $1250 fee."
        self.assertNotIn("UNSUPPORTED_SPECIFIC", codes(original, reply))

    def test_may_without_day_number_is_not_a_date(self):
        self.assertEqual(dg.check_draft_grounding("Hello.", "You may reach me by email."), [])


class RobustnessAndSafetyTests(unittest.TestCase):
    def test_non_string_input_raises(self):
        with self.assertRaises(TypeError):
            dg.check_draft_grounding(None, "text")

    def test_findings_are_deduplicated(self):
        found = dg.check_draft_grounding("Hi.", "I will call. I will call.")
        self.assertEqual(len([f for f in found if f["code"] == "COMMITMENT"]), 1)

    def test_report_never_raises_and_reports_failure(self):
        out = io.StringIO()
        with redirect_stdout(out):
            result = dg.report_grounding(None, "text")
        self.assertIsNone(result)
        self.assertIn("unavailable", out.getvalue())

    def test_report_prints_advisory_notice_when_clean(self):
        out = io.StringIO()
        with redirect_stdout(out):
            result = dg.report_grounding("Hi.", "Thank you for your email.")
        self.assertEqual(result, [])
        self.assertIn("No rule-based flags", out.getvalue())
        self.assertIn("cannot see attachments", out.getvalue())

    def test_module_has_no_gmail_openai_or_network_imports(self):
        tree = ast.parse((ROOT / "draft_grounding.py").read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add((node.module or "").split(".")[0])
        self.assertEqual(imported, {"re"})


class IntegrationWiringTests(unittest.TestCase):
    """The warning is displayed but never changes approval flow."""

    def load(self, filename, name, extra=None):
        source = ROOT / filename
        tree = ast.parse(source.read_text(encoding="utf-8"))
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
        module = ast.fix_missing_locations(ast.Module(body=[fn], type_ignores=[]))
        ns = dict(extra or {})
        exec(compile(module, str(source), "exec"), ns)
        return ns[name]

    def test_single_helper_reports_for_ai_reply(self):
        fn = self.load("gmail_drafts.py", "show_grounding_check")
        cand = {"row": {"body": REQUESTS_EMAIL}}
        out = io.StringIO()
        with redirect_stdout(out):
            result = fn(cand, "I acknowledge receipt of the updated project requirements.")
        self.assertIn("RECEIPT_OF_ITEM", {f["code"] for f in result})
        self.assertIn("GROUNDING CHECK", out.getvalue())

    def test_single_helper_handles_missing_body(self):
        fn = self.load("gmail_drafts.py", "show_grounding_check")
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertIsNone(fn({"row": {"body": ""}}, "reply"))
        self.assertIn("unavailable", out.getvalue())

    def test_batch_flagged_reply_still_requires_confirm_and_saves_only_then(self):
        saver = Mock(return_value={"id": "fake"})
        inputs = iter(["SAVE", "no"])
        review = self.load("yesterbox_batch_review.py", "review_proposal", {
            "ask": lambda _p: next(inputs),
            "write_replacement": Mock(),
            "still_safe_to_draft": Mock(return_value=True),
            "save_draft": saver,
        })
        cand = {
            "subject": "Requirements", "reply_to": "a@example.com",
            "row": {"body": REQUESTS_EMAIL, "sender": "A <a@example.com>"},
            "assessment": {"priority": "low", "summary": "s", "recommended_action": "r"},
        }
        out = io.StringIO()
        with redirect_stdout(out):
            result = review(
                1, 1, cand, "I acknowledge receipt of the updated project requirements.",
                "owner@example.com",
                evaluator=Mock(return_value={}), evaluation_printer=Mock(),
            )
        self.assertEqual(result, "skipped")
        saver.assert_not_called()
        self.assertIn("RECEIPT_OF_ITEM", out.getvalue())

    def test_batch_survives_grounding_failure(self):
        saver = Mock(return_value={"id": "fake"})
        inputs = iter(["SAVE", "CONFIRM"])
        review = self.load("yesterbox_batch_review.py", "review_proposal", {
            "ask": lambda _p: next(inputs),
            "write_replacement": Mock(),
            "still_safe_to_draft": Mock(return_value=True),
            "save_draft": saver,
        })
        cand = {
            "subject": "S", "reply_to": "a@example.com",
            "row": {"body": "Hello", "sender": "A"},
            "assessment": {"priority": "low", "summary": "s", "recommended_action": "r"},
        }
        with patch.object(dg, "report_grounding", side_effect=RuntimeError("boom")):
            out = io.StringIO()
            with redirect_stdout(out):
                result = review(1, 1, cand, "Thanks.", "owner@example.com",
                                evaluator=Mock(return_value={}), evaluation_printer=Mock())
        self.assertEqual(result, "saved")  # advisory failure never blocks the user's own CONFIRM
        self.assertIn("grounding check unavailable", out.getvalue())


class PromptTests(unittest.TestCase):
    def test_generator_prompt_contains_grounding_rules(self):
        source = (ROOT / "gmail_drafts.py").read_text(encoding="utf-8")
        for phrase in ("Receiving the EMAIL is not receiving documents",
                       "Never say you have attached anything",
                       "Do not state any date, time, or amount"):
            self.assertIn(phrase, source)


if __name__ == "__main__":
    unittest.main()
