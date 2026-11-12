from pathlib import Path
from evaluation.evaluate import CATEGORIES, load_jsonl


def test_portfolio_evaluation_dataset_is_fictional_and_well_formed():
    fixture = Path(__file__).resolve().parents[1] / 'evaluation' / 'portfolio_synthetic_gold.jsonl'
    gold = load_jsonl(fixture, mode='gold')
    assert len(gold) >= 12
    assert set(row['expected']['category'] for row in gold.values()) == set(CATEGORIES)
    assert all('@example.test' in row['input']['sender'] for row in gold.values())
    assert any(row['expected']['deadline'] is not None for row in gold.values())
