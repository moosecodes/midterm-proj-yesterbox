"""Offline contract checks for the Phase 2.5 synthetic gold dataset."""
from pathlib import Path

from evaluation.evaluate import evaluate, load_jsonl

DATASET = Path(__file__).resolve().parents[1] / 'evaluation' / 'fixtures_phase25.jsonl'


def test_extended_fixture_contract_and_coverage():
    gold = load_jsonl(DATASET, mode='gold')
    assert len(gold) >= 25
    assert len({x['expected']['category'] for x in gold.values()}) == 6
    assert {x['expected']['priority'] for x in gold.values()} == {'low', 'medium', 'high'}
    assert {x['expected']['needs_reply'] for x in gold.values()} == {True, False}
    assert any(x['expected']['deadline'] is not None for x in gold.values())
    assert any(x['expected']['deadline'] is None for x in gold.values())
    tags = {tag for row in gold.values() for tag in row['tags']}
    assert {'prompt_injection', 'forward', 'event_not_deadline', 'security', 'finance', 'reply', 'no_reply'} <= tags


def test_missing_predictions_cannot_inflate_scores():
    gold = load_jsonl(DATASET, mode='gold')
    report = evaluate(gold, {})
    assert report['total'] == len(gold)
    assert report['valid'] == 0
    assert report['coverage'] == 0
    assert report['deadline_exact_accuracy'] == 0
    assert report['needs_reply']['accuracy'] == 0


def test_partial_prediction_counts_as_missing():
    gold = load_jsonl(DATASET, mode='gold')
    first = next(iter(gold))
    record = gold[first]['expected']
    predicted = dict(record, summary='A synthetic case.', recommended_action='Review.')
    report = evaluate(gold, {first: {'id': first, 'assessment': predicted}})
    assert report['valid'] == 1
    assert report['missing_or_invalid'] == len(gold) - 1
    assert report['coverage'] < 1
