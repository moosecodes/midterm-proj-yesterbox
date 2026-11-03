import sqlite3
from types import SimpleNamespace

from api import usage


def _response(*, model='mock-model', prompt=100, completion=20):
    return SimpleNamespace(model=model, usage=SimpleNamespace(
        prompt_tokens=prompt, completion_tokens=completion))


def test_usage_is_scoped_and_isolated(monkeypatch, tmp_path):
    monkeypatch.setenv('YESTERBOX_USAGE_DB', str(tmp_path / 'usage.sqlite3'))
    assert not usage.record_response(_response())
    with usage.usage_scope('account-A', operation='assessment', job_id='job-1'):
        assert usage.record_response(_response())
    assert usage.summarize_owner('account-A')['calls'] == 1
    assert usage.summarize_owner('account-B')['calls'] == 0
    assert usage.summarize_owner('account-A')['estimated_usd'] is None


def test_usage_prices_only_explicit_model_match(monkeypatch, tmp_path):
    monkeypatch.setenv('YESTERBOX_USAGE_DB', str(tmp_path / 'usage.sqlite3'))
    monkeypatch.setenv('YESTERBOX_PRICED_MODEL', 'mock-model')
    monkeypatch.setenv('YESTERBOX_PRICE_INPUT_PER_1M_USD', '1')
    monkeypatch.setenv('YESTERBOX_PRICE_OUTPUT_PER_1M_USD', '5')
    with usage.usage_scope('account-A', operation='draft_preview'):
        assert usage.record_response(_response(prompt=1_000_000, completion=1_000_000))
        assert usage.record_response(_response(model='different-model'))
    result = usage.summarize_owner('account-A')
    assert result['calls'] == 2
    assert result['priced_calls'] == 1
    assert result['fully_priced'] is False
    assert result['estimated_usd'] == 6.0


def test_invalid_usage_not_stored(monkeypatch, tmp_path):
    monkeypatch.setenv('YESTERBOX_USAGE_DB', str(tmp_path / 'usage.sqlite3'))
    with usage.usage_scope('account-A', operation='assessment'):
        assert not usage.record_response(SimpleNamespace(model='x', usage=None))
        assert not usage.record_response(_response(prompt=-1))
    assert usage.summarize_owner('account-A')['calls'] == 0


def test_usage_db_has_no_content_columns(monkeypatch, tmp_path):
    monkeypatch.setenv('YESTERBOX_USAGE_DB', str(tmp_path / 'usage.sqlite3'))
    with usage.usage_scope('account-A', operation='assessment'):
        usage.record_response(_response())
    with sqlite3.connect(tmp_path / 'usage.sqlite3') as db:
        cols = {r[1] for r in db.execute('PRAGMA table_info(openai_usage)')}
    assert {'owner_id', 'prompt_tokens', 'completion_tokens', 'model', 'operation'} <= cols
    assert not ({'subject', 'body', 'prompt', 'response', 'api_key'} & cols)
