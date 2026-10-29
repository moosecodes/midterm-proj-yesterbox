"""Offline tests for the Phase C batch-evaluation integration.

No Gmail or OpenAI credentials, imports, or network requests are used.
"""

import ast
from contextlib import redirect_stdout
import io
from pathlib import Path
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]


def load_review():
    source = ROOT / "yesterbox_batch_review.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "review_proposal")
    module = ast.fix_missing_locations(ast.Module(body=[fn], type_ignores=[]))
    ns = {
        "ask": None, "write_replacement": Mock(return_value="My custom reply"),
        "still_safe_to_draft": Mock(return_value=True),
        "save_draft": Mock(return_value={"id": "fake-draft"}),
    }
    exec(compile(module, str(source), "exec"), ns)
    return ns


def candidate(with_body=True):
    data = {
        "subject": "Please confirm receipt",
        "reply_to": "sender@example.com",
        "assessment": {
            "priority": "low", "summary": "Confirmation request",
            "recommended_action": "Confirm receipt",
        },
    }
    if with_body:
        data["row"] = {"body": "Please confirm that you got my email.", "sender": "Tester <sender@example.com>"}
    return data


class BatchEvaluationTests(unittest.TestCase):
    def run_review(self, answers, *, reply="I received your email.", with_body=True, evaluator=None):
        ns = load_review()
        inputs = iter(answers)
        ns["ask"] = lambda _prompt: next(inputs)
        mock_judge = evaluator if evaluator is not None else Mock(return_value={"Relevance": {"score": 5}})
        mock_print = Mock()
        output = io.StringIO()
        with redirect_stdout(output):
            result = ns["review_proposal"](
                1, 1, candidate(with_body), reply, "owner@example.com",
                evaluator=mock_judge, evaluation_printer=mock_print,
            )
        return result, mock_judge, mock_print, ns, output.getvalue()

    def test_judge_rubric_treats_receipt_confirmation_as_action(self):
        tree = ast.parse((ROOT / "yesterbox_reply_evaluation.py").read_text())
        prompt = next(n.value.value for n in tree.body if isinstance(n, ast.Assign)
                      for t in n.targets if isinstance(t, ast.Name) and t.id == "JUDGE_PROMPT")
        self.assertIn("A receipt confirmation IS an action", prompt)
        self.assertIn("score Actionability", prompt)
        self.assertIn("5/5", prompt)

    def test_review_displays_evaluation_before_decision(self):
        result, evaluator, printer, ns, _ = self.run_review(["SKIP"])
        self.assertEqual(result, "skipped")
        evaluator.assert_called_once()
        self.assertEqual(evaluator.call_args.args[:3], (
            "Please confirm receipt", "Please confirm that you got my email.", "I received your email."))
        printer.assert_called_once_with({"Relevance": {"score": 5}}, standalone=False)
        ns["save_draft"].assert_not_called()

    def test_high_scores_never_automatically_save(self):
        result, _, _, ns, _ = self.run_review(["SKIP"])
        self.assertEqual(result, "skipped")
        ns["save_draft"].assert_not_called()

    def test_evaluation_failure_warns_and_never_autosaves(self):
        judge = Mock(side_effect=ValueError("invalid evaluation JSON"))
        result, _, printer, ns, output = self.run_review(["SKIP"], evaluator=judge)
        self.assertEqual(result, "skipped")
        self.assertIn("WARNING: AI evaluation unavailable", output)
        printer.assert_not_called()
        ns["save_draft"].assert_not_called()

    def test_missing_original_body_skips_evaluation(self):
        result, evaluator, _, ns, output = self.run_review(["SKIP"], with_body=False)
        self.assertEqual(result, "skipped")
        self.assertIn("original email body is missing", output)
        evaluator.assert_not_called()
        ns["save_draft"].assert_not_called()

    def test_no_ai_reply_skips_evaluation(self):
        result, evaluator, printer, ns, _ = self.run_review(["SKIP"], reply=None)
        self.assertEqual(result, "skipped")
        evaluator.assert_not_called()
        printer.assert_not_called()
        ns["save_draft"].assert_not_called()

    def test_edit_requires_confirmation_and_reports_score_scope(self):
        result, evaluator, _, ns, output = self.run_review(["EDIT", "nope"])
        self.assertEqual(result, "skipped")
        self.assertIn("not your edit", output)
        evaluator.assert_called_once()
        ns["save_draft"].assert_not_called()

    def test_explicit_confirmation_saves_once_after_review(self):
        result, evaluator, _, ns, _ = self.run_review(["SAVE", "CONFIRM"])
        self.assertEqual(result, "saved")
        evaluator.assert_called_once()
        ns["still_safe_to_draft"].assert_called_once()
        ns["save_draft"].assert_called_once()


if __name__ == "__main__":
    unittest.main()
