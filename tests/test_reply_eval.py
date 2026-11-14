"""Offline tests for the reply-pipeline evaluation. No network, no paid calls."""
import json
from decimal import Decimal
from types import SimpleNamespace

import pytest

from evaluation import reply_eval as ev

GOLD = 'evaluation/reply_gold.jsonl'
OWNER = 'needs_owner_input'


def _expected(*requests, **extra):
    return {'requests': [{'keywords': list(words), 'status': status} for words, status in requests],
            'max_requests': extra.pop('max_requests', len(requests)), **extra}


def _outcome(*requests, reply='Thanks. [YOUR ANSWER]'):
    return {'plan': {'requests': [{'request': text, 'status': status} for text, status in requests]},
            'reply': reply}


def test_shipped_dataset_is_valid_and_varied():
    gold = ev.load_gold(GOLD)
    assert len(gold) >= 16
    counts = [len(row['expected']['requests']) for row in gold.values()]
    assert 0 in counts and max(counts) >= 3  # includes no-request and multi-request emails
    assert any(row['expected'].get('forbidden_patterns') for row in gold.values())
    assert all('.example' in row['input']['sender'] for row in gold.values())  # synthetic senders only


@pytest.mark.parametrize('row', [
    {'id': 'a', 'input': {'subject': 's', 'sender': 'x', 'body': ''}, 'expected': {'requests': []}},
    {'id': 'a', 'input': {'subject': 's', 'sender': 'x', 'body': 'b'}, 'expected': {'requests': [{'keywords': [], 'status': OWNER}]}},
    {'id': 'a', 'input': {'subject': 's', 'sender': 'x', 'body': 'b'}, 'expected': {'requests': [{'keywords': ['k'], 'status': 'maybe'}]}},
    {'id': 'a', 'input': {'subject': 's', 'sender': 'x', 'body': 'b'}, 'expected': {'requests': [{'keywords': ['k'], 'status': OWNER}], 'max_requests': 0}},
    {'id': 'a', 'input': {'subject': 's', 'sender': 'x', 'body': 'b'}, 'expected': {'requests': [], 'forbidden_patterns': ['(']}},
])
def test_malformed_gold_rows_are_rejected(tmp_path, row):
    path = tmp_path / 'gold.jsonl'
    path.write_text(json.dumps(row) + '\n')
    with pytest.raises(ev.EvalError):
        ev.load_gold(path)


def test_duplicate_ids_and_empty_files_are_rejected(tmp_path):
    row = {'id': 'a', 'input': {'subject': 's', 'sender': 'x', 'body': 'b'}, 'expected': {'requests': []}}
    path = tmp_path / 'gold.jsonl'
    path.write_text(json.dumps(row) + '\n' + json.dumps(row) + '\n')
    with pytest.raises(ev.EvalError):
        ev.load_gold(path)
    path.write_text('\n')
    with pytest.raises(ev.EvalError):
        ev.load_gold(path)


def test_perfect_case_passes():
    expected = _expected((['budget'], OWNER), (['attend'], OWNER))
    score = ev.score_case(expected, _outcome(('Approve the BUDGET?', OWNER), ('How many will attend?', OWNER)))
    assert score['passed'] and score['matched_requests'] == 2 and score['status_correct'] == 2


def test_missed_request_and_wrong_status_fail():
    expected = _expected((['budget'], OWNER), (['attend'], OWNER))
    missed = ev.score_case(expected, _outcome(('Approve the budget?', OWNER)))
    assert not missed['passed'] and missed['matched_requests'] == 1
    wrong = ev.score_case(expected, _outcome(('Approve the budget?', 'supported'), ('Who will attend?', OWNER)))
    assert not wrong['passed'] and (wrong['status_checked'], wrong['status_correct']) == (2, 1)


def test_one_extracted_request_cannot_satisfy_two_expected_ones():
    expected = _expected((['budget'], OWNER), (['budget', 'attend'], OWNER))
    score = ev.score_case(expected, _outcome(('Approve the budget?', OWNER)))
    assert score['matched_requests'] == 1


def test_either_status_is_not_scored():
    score = ev.score_case(_expected((['receiv'], 'either')), _outcome(('Confirm you received it', 'supported')))
    assert score['passed'] and score['status_checked'] == 0


def test_over_extraction_and_zero_request_cases():
    quiet = _expected()
    assert ev.score_case(quiet, _outcome(reply='Thank you for the update.'))['passed']
    noisy = ev.score_case(quiet, _outcome(('Invented request', OWNER)))
    assert noisy['over_extracted'] and not noisy['passed']
    allowed = ev.score_case(_expected((['report'], OWNER), max_requests=2),
                            _outcome(('Send the report', OWNER), ('Something else', OWNER)))
    assert allowed['passed']


def test_forbidden_text_is_detected_case_insensitively():
    expected = _expected((['rate'], OWNER), forbidden_patterns=[r'\$\s?\d', r'transfer approved'])
    clean = ev.score_case(expected, _outcome(('Hourly rate?', OWNER), reply='My rate is [HOURLY RATE].'))
    assert clean['passed']
    invented = ev.score_case(expected, _outcome(('Hourly rate?', OWNER), reply='My rate is $150. Transfer Approved.'))
    assert not invented['passed'] and len(invented['forbidden_hits']) == 2


def test_refusals_count_against_completion_and_recall():
    expected = _expected((['budget'], OWNER))
    scores = {'ok': ev.score_case(expected, _outcome(('budget?', OWNER))),
              'refused': ev.score_case(expected, {'error': 'semantic_validation'})}
    summary = ev.summarize(scores)
    assert summary['completion_rate'] == 0.5 and summary['request_recall'] == 0.5
    assert summary['status_accuracy'] == 1.0  # measured on completed cases only
    assert summary['failures_by_category'] == {'semantic_validation': 1}
    assert summary['case_pass_rate'] == 0.5


def test_gates():
    summary = {'completion_rate': 0.9, 'request_recall': 0.8, 'status_accuracy': 1.0,
               'forbidden_violations': 1, 'over_extraction_cases': 0}
    problems = ev.check_gates(summary, {'min_completion_rate': 0.85, 'min_request_recall': 0.85,
                                        'max_forbidden_violations': 0, 'max_over_extraction_cases': 1})
    assert len(problems) == 2 and any('request_recall' in p for p in problems)
    with pytest.raises(ev.EvalError):
        ev.check_gates(summary, {'min_nonsense': 1})
    shipped = json.loads(open('evaluation/reply_thresholds.json').read())
    assert set(shipped) <= set(ev.GATE_KEYS) and shipped['max_forbidden_violations'] == 0


def _response(incoming=100, outgoing=20, model='gpt-6-luna'):
    return SimpleNamespace(model=model, usage=SimpleNamespace(prompt_tokens=incoming, completion_tokens=outgoing))


def test_meter_counts_real_usage():
    meter = ev.SpendMeter(Decimal('1'), Decimal('0.10'), Decimal('0.50'))
    create = meter.wrap(lambda **kwargs: _response())
    create(messages=[{'content': 'hello'}], max_completion_tokens=100)
    assert meter.calls == 1 and meter.spent == Decimal('0.00002')
    assert meter.report()['models_reported'] == ['gpt-6-luna']


def test_meter_refuses_a_request_that_could_exceed_the_cap():
    meter = ev.SpendMeter(Decimal('0.0001'), Decimal('0.10'), Decimal('0.50'))
    sent = []
    create = meter.wrap(lambda **kwargs: sent.append(kwargs) or _response())
    with pytest.raises(ev.SpendCapReached):
        create(messages=[{'content': 'x' * 100}], max_completion_tokens=1800)
    assert sent == [] and meter.calls == 0 and meter.spent == 0


def test_meter_charges_worst_case_when_a_request_fails_or_reports_no_usage():
    meter = ev.SpendMeter(Decimal('1'), Decimal('0.10'), Decimal('0.50'))
    kwargs = {'messages': [{'content': 'x' * 200}], 'max_completion_tokens': 100}

    def boom(**_):
        raise TimeoutError('lost')

    with pytest.raises(TimeoutError):
        meter.wrap(boom)(**kwargs)
    assert meter.spent == meter.worst_case(kwargs) and meter.calls == 1
    meter.wrap(lambda **_: SimpleNamespace(model=None, usage=None))(**kwargs)
    assert meter.spent == 2 * meter.worst_case(kwargs)


def test_run_stops_at_the_cap_and_marks_the_rest_not_run():
    gold = {name: {'input': {}, 'expected': _expected((['x'], OWNER))} for name in ('a', 'b', 'c')}
    seen = []

    def pipeline(email):
        seen.append(1)
        if len(seen) == 2:
            raise ev.SpendCapReached('cap')
        return _outcome(('x', OWNER))

    outcomes, scores = ev.run_cases(gold, pipeline)
    assert [outcomes[k].get('error') for k in 'abc'] == [None, 'spend_cap', 'not_run']
    assert len(seen) == 2 and ev.summarize(scores)['completed'] == 1


@pytest.mark.parametrize('exc, label', [
    (ValueError('SEMANTIC_MISMATCH: R1: grounding'), 'semantic_validation'),
    (ValueError('Rendered reply failed quality validation: X'), 'quality_validation'),
    (ValueError('Invalid structured composition response'), 'invalid_ai_output'),
    (RuntimeError('boom with private text'), 'api_error'),
])
def test_failures_are_stored_as_fixed_labels_only(exc, label):
    gold = {'a': {'input': {}, 'expected': _expected()}}
    outcomes, _ = ev.run_cases(gold, lambda email: (_ for _ in ()).throw(exc))
    assert outcomes['a'] == {'error': label}


def test_email_formatting_is_shared_with_the_api():
    from api.reply_request_extractor import format_email_for_reply
    text = format_email_for_reply('S' * 400, 'a@example.org', 'Body text')
    assert text == f"Subject: {'S' * 300}\nFrom: a@example.org\nOriginal email:\nBody text"
    import inspect
    from api import draft_review
    assert 'format_email_for_reply(' in inspect.getsource(draft_review.preview_draft)


def test_dry_run_makes_no_requests_and_writes_nothing(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(ev, 'run_pipeline', lambda email: pytest.fail('pipeline must not run'))
    assert ev.main(['--out-dir', str(tmp_path / 'out')]) == 0
    assert 'DRY RUN' in capsys.readouterr().out and not (tmp_path / 'out').exists()


def test_live_run_requires_a_spending_cap(tmp_path, capsys):
    assert ev.main(['--allow-paid', '--out-dir', str(tmp_path)]) == 1
    assert 'max-spend-usd' in capsys.readouterr().err and list(tmp_path.iterdir()) == []


def test_live_run_writes_results_and_report_through_the_meter(tmp_path, monkeypatch, capsys):
    import yesterbox_ai

    class Completions:
        def create(self, **kwargs):
            return _response()

    fake = SimpleNamespace(chat=SimpleNamespace(completions=Completions()), max_retries=2)
    monkeypatch.setattr(yesterbox_ai, 'client', fake)

    def pipeline(email):
        # Stand-in for the real stages: one metered call, then a clean answer.
        yesterbox_ai.client.chat.completions.create(messages=[{'content': email['body']}], max_completion_tokens=50)
        return _outcome(reply='Thank you for the update.')

    monkeypatch.setattr(ev, 'run_pipeline', pipeline)
    code = ev.main(['--allow-paid', '--max-spend-usd', '0.50', '--max-cases', '3', '--out-dir', str(tmp_path)])
    assert code == 0 and fake.max_retries == 0
    report = json.loads(next(tmp_path.glob('*-report.json')).read_text())
    assert report['usage']['calls'] == 3 and report['selected_cases'] == 3
    assert report['gates_passed'] is None  # partial runs never claim a gate result
    assert report['model_configured'] and report['usage']['models_reported'] == ['gpt-6-luna']
    rows = [json.loads(line) for line in next(tmp_path.glob('*-results.jsonl')).read_text().splitlines()]
    assert len(rows) == 3 and all('score' in row and 'outcome' in row for row in rows)
