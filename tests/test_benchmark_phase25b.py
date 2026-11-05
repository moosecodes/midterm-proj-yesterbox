"""Offline guards for the paid benchmark entry point."""
from decimal import Decimal
from pathlib import Path
import json

from evaluation import benchmark_phase25 as bm


def gold_path():
    return Path(__file__).resolve().parents[1] / 'evaluation' / 'fixtures_phase25.jsonl'


def test_default_dry_run_never_calls_openai_or_writes(tmp_path, monkeypatch):
    monkeypatch.setattr(bm, 'run_one', lambda row: (_ for _ in ()).throw(AssertionError('live call')))
    out, report = tmp_path / 'pred.jsonl', tmp_path / 'report.json'
    assert bm.main(['--gold', str(gold_path()), '--out', str(out), '--report', str(report)]) == 0
    assert not out.exists() and not report.exists()


def test_paid_requires_budget_before_model_calls(tmp_path, monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'synthetic-test-key')
    monkeypatch.setattr(bm, 'run_one', lambda row: (_ for _ in ()).throw(AssertionError('live call')))
    out = tmp_path / 'pred.jsonl'
    args = ['--gold', str(gold_path()), '--out', str(out), '--report', str(tmp_path / 'r.json'), '--allow-paid']
    assert bm.main(args) == 1
    assert bm.main(args + ['--max-spend-usd', '0.000001']) == 1
    assert not out.exists()


def test_live_fake_runner_creates_scored_partial_run(tmp_path, monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'synthetic-test-key')
    def fake(row):
        return {'category': 'Routine Updates & Check-ins', 'priority': 'medium', 'needs_reply': True,
                'summary': 'Synthetic summary.', 'recommended_action': 'Review.', 'deadline': None}
    monkeypatch.setattr(bm, 'run_one', fake)
    out, report = tmp_path / 'pred.jsonl', tmp_path / 'report.json'
    args = ['--gold', str(gold_path()), '--out', str(out), '--report', str(report),
            '--allow-paid', '--max-spend-usd', '1', '--max-cases', '2']
    assert bm.main(args) == 0
    records = [json.loads(line) for line in out.read_text().splitlines()]
    assert len(records) == 2
    result = json.loads(report.read_text())
    assert result['total'] == 26 and result['valid'] == 2
    assert result['gates_passed'] is None
    # Never overwrite a benchmark run.
    assert bm.main(args) == 1


def test_cost_envelope_scales_with_cases():
    assert bm.cost_envelope(2, Decimal('0.15'), Decimal('0.60')) == 2 * bm.cost_envelope(1, Decimal('0.15'), Decimal('0.60'))


def test_live_uses_assessor_client_with_zero_sdk_retries(monkeypatch):
    import sys
    from types import SimpleNamespace
    class FakeClient:
        def with_options(self, *, max_retries):
            assert max_retries == 0
            return 'no-retry-client'
    fake = SimpleNamespace(client=FakeClient())
    def assess(row):
        assert fake.client == 'no-retry-client'
        assert row == {'subject': 'synthetic'}
        return {'priority': 'low'}
    fake.assess_email = assess
    monkeypatch.setitem(sys.modules, 'email_assessment', fake)
    assert bm.run_one({'subject': 'synthetic'}) == {'priority': 'low'}
