"""Offline verification of SINGLE-mode advisory evaluation and draft protections."""

import ast
from contextlib import redirect_stdout
import io
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'gmail_drafts.py'


def load_func(name, fake_globals):
    tree = ast.parse(SCRIPT.read_text(encoding='utf-8'))
    f = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    namespace = dict(fake_globals)
    exec(compile(ast.fix_missing_locations(ast.Module(body=[f], type_ignores=[])), str(SCRIPT), 'exec'), namespace)
    return namespace[name]


def candidate(body='Please confirm receipt of this email.'):
    return {
        'subject': 'Meeting request', 'reply_to': 'sender@example.com',
        'row': {'body': body, 'sender': 'Sender <sender@example.com>'},
    }


class Row(dict):
    name = 'msg-1'


class FakeDf:
    empty = False
    def __init__(self):
        self.row = Row(date_received='10/29/2026', sender='Sender <sender@example.com>',
                       subject='Meeting request', body='Please confirm receipt.',
                       gmail_thread_id='thread-1')
        self.iloc = [self.row]
    def copy(self):
        return self
    def __len__(self):
        return 1
    def iterrows(self):
        yield 'msg-1', self.row


def run_single(answers, *, eligible=True, reply='Received, thank you.'):
    df = FakeDf()
    a = {'category':'Routine Updates & Check-ins', 'priority':'low',
         'summary':'Please confirm receipt.', 'recommended_action':'Acknowledge receipt.',
         'needs_reply':True}
    c = candidate(df.row['body'])
    c['row'] = df.row
    c['assessment'] = a
    c['thread_id'] = 'thread-1'
    mocks = {
        'get_gmail_service': Mock(),
        'fetch_emails': Mock(return_value=df),
        'assess_inbox': Mock(return_value={'msg-1': a}),
        'find_candidates': Mock(return_value=[c] if eligible else []),
        'build_manual_candidate': Mock(return_value=c),
        'generate_reply': Mock(return_value=reply),
        'show_ai_reply_evaluation': Mock(return_value=True),
        'show_grounding_check': Mock(return_value=[]),
        'preview_email': Mock(return_value='Please confirm receipt.'),
        'safe_to_save_now': Mock(return_value=True),
        'save_draft': Mock(return_value={'id':'test-draft'}),
        'textwrap': SimpleNamespace(fill=lambda s, width:s),
        'input': lambda _='': next(inputs),
    }
    mocks['get_gmail_service'].return_value.users().getProfile().execute.return_value = {'emailAddress':'owner@example.com'}
    inputs = iter(answers)
    main = load_func('main', mocks)
    output=io.StringIO()
    with redirect_stdout(output):
        main()
    return mocks, output.getvalue()


class SingleEvaluationTests(unittest.TestCase):
    def test_single_mode_runs_grounding_check_but_still_needs_confirmation(self):
        mocks, _ = run_single(['1', 'CREATE', 'no'], eligible=True)
        mocks['show_grounding_check'].assert_called_once()
        mocks['save_draft'].assert_not_called()

    def test_evaluates_grounded_reply_and_prints_score(self):
        evaluator = Mock(return_value={'Factual Accuracy': {'score': 5}})
        printer = Mock()
        function = load_func('show_ai_reply_evaluation', {'print':print})
        with redirect_stdout(io.StringIO()):
            result = function(candidate(), 'I confirm receipt of your email.',
                              evaluator=evaluator, evaluation_printer=printer)
        self.assertTrue(result)
        self.assertEqual(evaluator.call_args.args[:3], (
            'Meeting request','Please confirm receipt of this email.',
            'I confirm receipt of your email.'))
        self.assertEqual(evaluator.call_args.kwargs['recipient'],'sender@example.com')
        printer.assert_called_once_with({'Factual Accuracy': {'score': 5}}, standalone=False)

    def test_skips_missing_original_body(self):
        evaluator=Mock()
        fn=load_func('show_ai_reply_evaluation',{})
        with redirect_stdout(io.StringIO()) as out:
            result=fn(candidate(''), 'I received this.', evaluator=evaluator, evaluation_printer=Mock())
        self.assertFalse(result)
        self.assertIn('original email body is missing',out.getvalue())
        evaluator.assert_not_called()

    def test_evaluation_failure_is_explicit_and_does_not_throw(self):
        evaluator=Mock(side_effect=ValueError('invalid evaluation JSON'))
        fn=load_func('show_ai_reply_evaluation',{})
        with redirect_stdout(io.StringIO()) as out:
            result=fn(candidate(),'Thanks.',evaluator=evaluator,evaluation_printer=Mock())
        self.assertFalse(result)
        self.assertIn('WARNING: AI evaluation unavailable',out.getvalue())

    def test_no_reply_skips_judge(self):
        evaluator=Mock()
        fn=load_func('show_ai_reply_evaluation',{})
        for reply in (None,'','NO_REPLY',' no_reply '):
            with self.subTest(reply=reply):
                self.assertFalse(fn(candidate(),reply,evaluator=evaluator,evaluation_printer=Mock()))
        evaluator.assert_not_called()

    def test_single_mode_evaluates_before_user_chooses_to_cancel(self):
        mocks, output = run_single(['1',''],eligible=True)
        mocks['show_ai_reply_evaluation'].assert_called_once()
        mocks['save_draft'].assert_not_called()
        self.assertIn('DRAFT OPTIONS',output)

    def test_single_mode_no_evaluation_for_unavailable_ai_reply(self):
        mocks, output=run_single(['1',''],eligible=True,reply='NO_REPLY')
        mocks['show_ai_reply_evaluation'].assert_not_called()
        mocks['save_draft'].assert_not_called()
        self.assertIn('CREATE - Unavailable',output)

    def test_manual_only_path_does_not_call_evaluator(self):
        mocks, output = run_single(['1','MANUAL','My reply','END',''],eligible=False)
        mocks['show_ai_reply_evaluation'].assert_not_called()
        mocks['save_draft'].assert_not_called()
        self.assertIn('FINAL DRAFT PREVIEW',output)

    def test_evaluated_ai_reply_requires_separate_create_confirmation(self):
        mocks, _=run_single(['1','CREATE',''],eligible=True)
        mocks['show_ai_reply_evaluation'].assert_called_once()
        mocks['save_draft'].assert_not_called()
        mocks['safe_to_save_now'].assert_not_called()

    def test_saving_after_create_confirmation_rechecks_safety(self):
        mocks, _=run_single(['1','CREATE','CREATE'],eligible=True)
        mocks['show_ai_reply_evaluation'].assert_called_once()
        mocks['safe_to_save_now'].assert_called_once()
        mocks['save_draft'].assert_called_once()


if __name__=='__main__':
    unittest.main()
