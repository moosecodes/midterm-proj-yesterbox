"""Phase 3.1: pricing alias and production-only configuration regressions."""
from types import SimpleNamespace
import sqlite3
from cryptography.fernet import Fernet
from api import quota, usage
from api.preflight import check_production_config


def test_dated_model_alias_is_priced(monkeypatch, tmp_path):
    db = tmp_path / 'usage.sqlite3'
    monkeypatch.setenv('YESTERBOX_USAGE_DB', str(db))
    monkeypatch.setenv('YESTERBOX_PRICED_MODEL', 'gpt-4o-mini')
    monkeypatch.setenv('YESTERBOX_PRICE_INPUT_PER_1M_USD', '0.15')
    monkeypatch.setenv('YESTERBOX_PRICE_OUTPUT_PER_1M_USD', '0.60')
    with usage.usage_scope('owner', operation='assessment'):
        assert usage.record_response(SimpleNamespace(model='gpt-4o-mini-2024-07-18', usage=SimpleNamespace(prompt_tokens=1000, completion_tokens=100)))
    with sqlite3.connect(db) as con:
        assert con.execute('SELECT estimated_usd FROM openai_usage').fetchone()[0] == '0.00021'


def test_unknown_model_remains_unpriced(monkeypatch, tmp_path):
    db = tmp_path / 'usage.sqlite3'
    monkeypatch.setenv('YESTERBOX_USAGE_DB', str(db))
    monkeypatch.setenv('YESTERBOX_PRICED_MODEL', 'gpt-4o-mini')
    monkeypatch.setenv('YESTERBOX_PRICE_INPUT_PER_1M_USD', '0.15')
    monkeypatch.setenv('YESTERBOX_PRICE_OUTPUT_PER_1M_USD', '0.60')
    with usage.usage_scope('owner', operation='assessment'):
        assert usage.record_response(SimpleNamespace(model='gpt-4o-mini-cheap-2024-07-18', usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1)))
    with sqlite3.connect(db) as con:
        assert con.execute('SELECT estimated_usd FROM openai_usage').fetchone()[0] is None


def _prod_env():
    names = ('JOBS','ACCOUNTS','USAGE','DRAFT_LEDGER','SESSIONS','OAUTH_STATE','SECURITY','WORKER_STATE')
    env = {f'YESTERBOX_{name}_DB': f'/app/.yesterbox_cache/{name.lower()}.sqlite3' for name in names}
    env.update(YESTERBOX_ENV='production', YESTERBOX_MULTIUSER='1', YESTERBOX_COOKIE_SECURE='1',
               YESTERBOX_GOOGLE_REDIRECT_URI='https://app.example.org/auth/callback', YESTERBOX_FRONTEND_URL='https://app.example.org/',
               YESTERBOX_SESSION_SECRET='x'*64, YESTERBOX_TOKEN_ENCRYPTION_KEY=Fernet.generate_key().decode(),
               YESTERBOX_AI_QUOTAS_REQUIRED='1', YESTERBOX_AI_DAILY_USD='0.25', YESTERBOX_AI_MONTHLY_USD='5',
               YESTERBOX_MODEL='gpt-6-luna', YESTERBOX_PRICED_MODEL='gpt-6-luna', YESTERBOX_PRICE_INPUT_PER_1M_USD='0.10',
               YESTERBOX_PRICE_OUTPUT_PER_1M_USD='0.50')
    return env


def test_complete_production_environment_passes():
    assert check_production_config(_prod_env()) == []


def test_missing_spending_guard_fails_closed():
    env = _prod_env()
    env.pop('YESTERBOX_AI_QUOTAS_REQUIRED')
    assert any('quotas' in message.lower() for message in check_production_config(env))


def test_unpriced_budget_and_bad_path_fail_closed():
    env = _prod_env()
    env['YESTERBOX_AI_DAILY_USD'] = 'NaN'
    env['YESTERBOX_USAGE_DB'] = '/tmp/usage.sqlite3'
    issues = check_production_config(env)
    assert any('YESTERBOX_AI_DAILY_USD' in issue for issue in issues)
    assert any('YESTERBOX_USAGE_DB' in issue for issue in issues)


def test_daily_exceeds_monthly_fails_closed():
    env = _prod_env()
    env['YESTERBOX_AI_DAILY_USD'] = '6'
    assert any('Daily AI budget' in issue for issue in check_production_config(env))
