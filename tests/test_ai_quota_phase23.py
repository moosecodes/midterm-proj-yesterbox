from types import SimpleNamespace
import sqlite3
import pytest
from api import quota, usage

class StubClient:
    def __init__(self, should_fail=False, model='gpt-4o-mini'):
        self.calls = 0
        self.should_fail = should_fail
        self.model = model
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
    def with_options(self, **opts):
        assert opts == {'max_retries': 0}
        return self
    def create(self, **kwargs):
        self.calls += 1
        assert kwargs['max_tokens'] == 200
        if self.should_fail:
            raise TimeoutError('private text')
        return SimpleNamespace(model=self.model, usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20))

@pytest.fixture
def configured(monkeypatch, tmp_path):
    monkeypatch.setenv('YESTERBOX_USAGE_DB', str(tmp_path / 'usage.sqlite3'))
    monkeypatch.setenv('YESTERBOX_AI_DAILY_USD', '0.01')
    monkeypatch.setenv('YESTERBOX_AI_MONTHLY_USD', '0.05')
    monkeypatch.setenv('YESTERBOX_PRICED_MODEL', 'gpt-4o-mini')
    monkeypatch.setenv('YESTERBOX_PRICE_INPUT_PER_1M_USD', '1')
    monkeypatch.setenv('YESTERBOX_PRICE_OUTPUT_PER_1M_USD', '1')
    return tmp_path

def call(client):
    return quota.completion(client, model='gpt-4o-mini', max_tokens=200,
                            messages=[{'role':'user','content':'example'}])

def test_success_is_tracked_and_reservation_released(configured):
    with usage.usage_scope('a', operation='assessment'):
        call(StubClient())
    assert usage.summarize_owner('a')['calls'] == 1
    with sqlite3.connect(configured / 'usage.sqlite3') as db:
        assert db.execute('SELECT COUNT(*) FROM ai_budget_reservations').fetchone()[0] == 0

def test_budget_blocks_before_provider_call(configured, monkeypatch):
    monkeypatch.setenv('YESTERBOX_AI_DAILY_USD', '0.0001')
    client = StubClient()
    with usage.usage_scope('a', operation='assessment'):
        with pytest.raises(quota.BudgetExceeded):
            call(client)
    assert client.calls == 0

def test_account_isolation(configured, monkeypatch):
    monkeypatch.setenv('YESTERBOX_AI_DAILY_USD', '0.0005')
    client = StubClient()
    with usage.usage_scope('a', operation='assessment'):
        call(client)
        with pytest.raises(quota.BudgetExceeded):
            call(client)
    with usage.usage_scope('b', operation='assessment'):
        call(client)
    assert client.calls == 2

def test_provider_failure_holds_reservation(configured, monkeypatch):
    monkeypatch.setenv('YESTERBOX_AI_DAILY_USD', '0.0005')
    client = StubClient(should_fail=True)
    with usage.usage_scope('a', operation='draft_preview'):
        with pytest.raises(TimeoutError):
            call(client)
        with pytest.raises(quota.BudgetExceeded):
            call(client)
    assert client.calls == 1
    with sqlite3.connect(configured / 'usage.sqlite3') as db:
        assert db.execute("SELECT state FROM ai_budget_reservations").fetchone()[0] == 'unknown'

def test_missing_pricing_fails_closed(configured, monkeypatch):
    monkeypatch.delenv('YESTERBOX_PRICE_INPUT_PER_1M_USD')
    client = StubClient()
    with usage.usage_scope('a', operation='assessment'):
        with pytest.raises(quota.BudgetConfigurationError):
            call(client)
    assert client.calls == 0

def test_unpriced_historical_usage_fails_closed(configured):
    with usage.usage_scope('a', operation='assessment'):
        assert usage.record_response(SimpleNamespace(model='different',usage=SimpleNamespace(prompt_tokens=10,completion_tokens=1)))
        client = StubClient()
        with pytest.raises(quota.BudgetConfigurationError):
            call(client)
        assert client.calls == 0

def test_legacy_scope_unchanged(configured):
    client = StubClient()
    call(client)
    assert client.calls == 1
