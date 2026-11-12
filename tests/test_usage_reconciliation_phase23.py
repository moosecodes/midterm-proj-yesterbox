import importlib.util
import sqlite3

import pytest
from decimal import Decimal
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[1] / 'tools' / 'reconcile_ai_usage.py'
spec = importlib.util.spec_from_file_location('reconcile_ai_usage', MODULE_PATH)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


@pytest.fixture(autouse=True)
def prices_are_for_the_recorded_model(monkeypatch):
    # These rows predate the model migration; the prices passed in are theirs.
    monkeypatch.setenv('YESTERBOX_PRICED_MODEL', 'gpt-4o-mini')


def make_db(path, model='gpt-4o-mini-2024-07-18'):
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE openai_usage(id TEXT PRIMARY KEY, owner_id TEXT, model TEXT, recorded_at TEXT, prompt_tokens INTEGER, completion_tokens INTEGER, estimated_usd TEXT)')
        db.execute('INSERT INTO openai_usage VALUES (?, ?, ?, ?, ?, ?, ?)', ('abc', 'tenant-1', model, '2026-11-05T00:00:00+00:00', 1000, 100, None))


def test_preview_does_not_mutate(tmp_path):
    p = tmp_path / 'usage.sqlite3'
    make_db(p)
    m.migrate(p, Decimal('0.15'), Decimal('0.60'))
    with sqlite3.connect(p) as db:
        assert db.execute('SELECT estimated_usd FROM openai_usage').fetchone()[0] is None
    assert len(list(tmp_path.glob('*backup*'))) == 0


def test_apply_creates_backup_and_preserves_tokens(tmp_path):
    p = tmp_path / 'usage.sqlite3'
    make_db(p)
    m.migrate(p, Decimal('0.15'), Decimal('0.60'), apply=True)
    with sqlite3.connect(p) as db:
        cost, tokens, model = db.execute('SELECT estimated_usd, prompt_tokens, model FROM openai_usage').fetchone()
    assert Decimal(cost) == Decimal('0.00021')
    assert tokens == 1000
    assert model == 'gpt-4o-mini-2024-07-18'
    backup = list(tmp_path.glob('usage.sqlite3.before-price-backfill-*.sqlite3'))
    assert len(backup) == 1
    with sqlite3.connect(backup[0]) as db:
        assert db.execute('SELECT estimated_usd FROM openai_usage').fetchone()[0] is None


def test_unknown_model_fails_without_changes(tmp_path):
    p = tmp_path / 'usage.sqlite3'
    make_db(p, model='unknown-model')
    try:
        m.migrate(p, Decimal('0.15'), Decimal('0.60'), apply=True)
    except ValueError as exc:
        assert 'refusing migration' in str(exc)
    else:
        assert False, 'Expected refusal'
    with sqlite3.connect(p) as db:
        assert db.execute('SELECT estimated_usd FROM openai_usage').fetchone()[0] is None


def test_prices_for_one_model_are_never_applied_to_another(tmp_path, monkeypatch):
    monkeypatch.setenv('YESTERBOX_PRICED_MODEL', 'gpt-6-luna')
    p = tmp_path / 'usage.sqlite3'
    make_db(p)  # holds a gpt-4o-mini row
    with pytest.raises(ValueError, match='refusing migration'):
        m.migrate(p, Decimal('0.10'), Decimal('0.50'), apply=True)
    with sqlite3.connect(p) as db:
        assert db.execute('SELECT estimated_usd FROM openai_usage').fetchone()[0] is None


def test_dated_snapshot_of_the_priced_model_is_accepted(tmp_path, monkeypatch):
    monkeypatch.setenv('YESTERBOX_PRICED_MODEL', 'gpt-6-luna')
    p = tmp_path / 'usage.sqlite3'
    make_db(p, model='gpt-6-luna-2026-09-22')
    m.migrate(p, Decimal('0.10'), Decimal('0.50'), apply=True)
    with sqlite3.connect(p) as db:
        assert Decimal(db.execute('SELECT estimated_usd FROM openai_usage').fetchone()[0]) == Decimal('0.00015')
