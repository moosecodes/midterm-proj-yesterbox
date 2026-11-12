"""One setting chooses the model, and each model family gets valid parameters.

No network and no credentials required.
"""
from types import SimpleNamespace

import pytest

import yesterbox_model as ym
from api import quota, usage


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv('YESTERBOX_MODEL', raising=False)
    monkeypatch.delenv('YESTERBOX_REASONING_EFFORT', raising=False)


def test_default_and_override(monkeypatch):
    assert ym.configured_model() == ym.DEFAULT_MODEL == 'gpt-6-luna'
    monkeypatch.setenv('YESTERBOX_MODEL', '  another-model  ')
    assert ym.configured_model() == 'another-model'
    assert ym.configured_model({'YESTERBOX_MODEL': ''}) == ym.DEFAULT_MODEL


@pytest.mark.parametrize('model', ['gpt-4o-mini', 'gpt-4o-mini-2024-07-18', 'gpt-4.1-mini', 'gpt-4-turbo', 'gpt-3.5-turbo'])
def test_legacy_models_keep_their_parameters(model):
    assert ym.request_options(model, max_output_tokens=800) == {'max_tokens': 800, 'temperature': 0}


@pytest.mark.parametrize('model', ['gpt-6-luna', 'gpt-6-luna-2026-09-22', 'gpt-5-mini', 'gpt-40-future'])
def test_newer_models_never_receive_max_tokens(model):
    options = ym.request_options(model, max_output_tokens=800)
    assert options == {'max_completion_tokens': 800, 'reasoning_effort': 'none', 'temperature': 0}


def test_temperature_is_only_sent_when_reasoning_is_off(monkeypatch):
    monkeypatch.setenv('YESTERBOX_REASONING_EFFORT', 'Low')
    assert ym.request_options('gpt-6-luna', max_output_tokens=10) == {
        'max_completion_tokens': 10, 'reasoning_effort': 'low'}
    monkeypatch.setenv('YESTERBOX_REASONING_EFFORT', 'not valid!')
    with pytest.raises(ValueError):
        ym.request_options('gpt-6-luna')


def test_snapshot_matching_is_strict():
    assert ym.matches_model('gpt-6-luna', 'gpt-6-luna')
    assert ym.matches_model('gpt-6-luna', 'gpt-6-luna-2026-09-22')
    assert not ym.matches_model('gpt-6-luna', 'gpt-6-luna-pro-2026-09-22')
    assert not ym.matches_model('gpt-6-luna', 'gpt-6-lunatic')
    assert not ym.matches_model('gpt-6', 'gpt-6-luna')
    assert not ym.matches_model('', 'gpt-6-luna')
    assert usage._matches_priced_model('gpt-4o-mini', 'gpt-4o-mini-2024-07-18')


class Client:
    def __init__(self, model):
        self.model, self.calls = model, []
        self.chat = SimpleNamespace(completions=self)

    def with_options(self, **kwargs):
        assert kwargs == {'max_retries': 0}
        return self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(model=self.model, choices=[],
                               usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20))


MESSAGES = [{'role': 'user', 'content': 'hello'}]


def test_unmetered_call_sends_model_specific_parameters():
    client = Client('gpt-6-luna-2026-09-22')
    quota.completion(client, model='gpt-6-luna', max_tokens=300, temperature=0,
                     messages=MESSAGES, response_format={'type': 'json_object'})
    sent = client.calls[0]
    assert 'max_tokens' not in sent
    assert sent['max_completion_tokens'] == 300 and sent['reasoning_effort'] == 'none'
    assert sent['temperature'] == 0 and sent['response_format'] == {'type': 'json_object'}


def test_metered_call_reserves_and_prices_the_new_model(monkeypatch, tmp_path):
    monkeypatch.setenv('YESTERBOX_USAGE_DB', str(tmp_path / 'usage.sqlite3'))
    monkeypatch.setenv('YESTERBOX_ACCOUNTS_DB', str(tmp_path / 'accounts.sqlite3'))
    monkeypatch.setenv('YESTERBOX_AI_QUOTAS_REQUIRED', '1')
    monkeypatch.setenv('YESTERBOX_AI_DAILY_USD', '1')
    monkeypatch.setenv('YESTERBOX_AI_MONTHLY_USD', '5')
    monkeypatch.setenv('YESTERBOX_PRICED_MODEL', 'gpt-6-luna')
    monkeypatch.setenv('YESTERBOX_PRICE_INPUT_PER_1M_USD', '0.10')
    monkeypatch.setenv('YESTERBOX_PRICE_OUTPUT_PER_1M_USD', '0.50')
    client = Client('gpt-6-luna-2026-09-22')
    with usage.usage_scope('owner-1', operation='assessment'):
        quota.completion(client, model='gpt-6-luna', max_tokens=300, messages=MESSAGES)
    assert client.calls[0]['max_completion_tokens'] == 300 and 'max_tokens' not in client.calls[0]
    summary = usage.summarize_owner('owner-1')
    # 100 input at $0.10/M + 20 output at $0.50/M
    assert summary['estimated_usd'] == pytest.approx(0.00002)
    assert summary['priced_calls'] == summary['calls'] == 1


def test_cli_judge_and_deadline_calls_use_the_shared_options(monkeypatch):
    import yesterbox_reply_evaluation as judge
    client = Client('gpt-6-luna')
    monkeypatch.setattr(judge, 'MODEL', 'gpt-6-luna')
    with pytest.raises(Exception):
        # The fake returns no choices; only the request shape matters here.
        judge.evaluate_reply('Subject', 'Original email', 'Proposed reply', client=client)
    sent = client.calls[0]
    assert sent['model'] == 'gpt-6-luna' and 'max_tokens' not in sent
    assert sent['reasoning_effort'] == 'none' and sent['temperature'] == 0
