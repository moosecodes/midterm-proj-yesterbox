from cryptography.fernet import Fernet
from api.preflight import check_production_config


def good_env():
    return {'YESTERBOX_ENV':'production', 'YESTERBOX_MULTIUSER':'1',
            'YESTERBOX_COOKIE_SECURE':'1', 'YESTERBOX_GOOGLE_REDIRECT_URI':'https://app.example.com/auth/callback', 'YESTERBOX_FRONTEND_URL':'https://app.example.com/',
            'YESTERBOX_SESSION_SECRET':'s'*64, 'YESTERBOX_TOKEN_ENCRYPTION_KEY':Fernet.generate_key().decode(),
            'YESTERBOX_JOBS_DB':'/app/.yesterbox_cache/jobs.sqlite3', 'YESTERBOX_ACCOUNTS_DB':'/app/.yesterbox_cache/accounts.sqlite3',
            'YESTERBOX_AI_QUOTAS_REQUIRED':'1', 'YESTERBOX_AI_DAILY_USD':'0.25', 'YESTERBOX_AI_MONTHLY_USD':'5',
            'YESTERBOX_MODEL':'gpt-6-luna', 'YESTERBOX_PRICED_MODEL':'gpt-6-luna', 'YESTERBOX_PRICE_INPUT_PER_1M_USD':'0.10',
            'YESTERBOX_PRICE_OUTPUT_PER_1M_USD':'0.50',
            **{name:'/app/.yesterbox_cache/'+name.lower()+'.sqlite3' for name in (
              'YESTERBOX_USAGE_DB','YESTERBOX_DRAFT_LEDGER_DB','YESTERBOX_SESSIONS_DB',
              'YESTERBOX_OAUTH_STATE_DB','YESTERBOX_SECURITY_DB','YESTERBOX_WORKER_STATE_DB')}}

def test_valid_production_env():
    assert check_production_config(good_env()) == []

def test_rejects_insecure_settings():
    env = good_env(); env['OAUTHLIB_INSECURE_TRANSPORT']='1';env['YESTERBOX_COOKIE_SECURE']='0'
    env['YESTERBOX_GOOGLE_REDIRECT_URI']='http://127.0.0.1:8000/auth/callback'
    issues=check_production_config(env)
    assert len(issues) >= 3

def test_rejects_missing_key_and_databases():
    env=good_env();env.pop('YESTERBOX_TOKEN_ENCRYPTION_KEY');env.pop('YESTERBOX_ACCOUNTS_DB')
    assert len(check_production_config(env)) == 2


def test_priced_model_must_be_the_configured_model():
    env = good_env(); env['YESTERBOX_MODEL'] = 'some-newer-model'
    issues = check_production_config(env)
    assert len(issues) == 1 and 'some-newer-model' in issues[0]
    env['YESTERBOX_PRICED_MODEL'] = 'some-newer-model'
    assert check_production_config(env) == []


def test_default_model_applies_when_setting_is_absent():
    from yesterbox_model import DEFAULT_MODEL
    env = good_env(); env.pop('YESTERBOX_MODEL'); env['YESTERBOX_PRICED_MODEL'] = DEFAULT_MODEL
    assert check_production_config(env) == []
    env['YESTERBOX_PRICED_MODEL'] = 'gpt-4o-mini'
    assert len(check_production_config(env)) == 1


def test_frontend_redirect_must_be_same_origin_root():
    for url in ('http://127.0.0.1:5173/', 'https://other.example.com/',
                'https://app.example.com.evil.org/', 'https://app.example.com/next',
                'https://app.example.com/?next=https://evil.org',
                'https://user@app.example.com/', 'https://app.example.com/#x'):
        env = good_env(); env['YESTERBOX_FRONTEND_URL'] = url
        assert len(check_production_config(env)) == 1, url
    env = good_env(); env.pop('YESTERBOX_FRONTEND_URL')
    # Unset falls back to the development address, which production rejects.
    assert len(check_production_config(env)) == 1


def test_callback_refuses_unsafe_redirect_before_touching_sign_in_state(monkeypatch):
    import pytest
    from types import SimpleNamespace
    from fastapi import HTTPException
    from api import web_auth

    monkeypatch.setenv('YESTERBOX_ENV', 'production')
    monkeypatch.setenv('YESTERBOX_GOOGLE_REDIRECT_URI', 'https://app.example.com/auth/callback')
    monkeypatch.setenv('YESTERBOX_FRONTEND_URL', 'https://evil.example.org/')
    session = {'oauth_state': 'state-value'}
    monkeypatch.setattr(web_auth.oauth_state_store, 'consume',
                        lambda state: (_ for _ in ()).throw(AssertionError('state consumed')))
    with pytest.raises(HTTPException) as err:
        web_auth.callback(SimpleNamespace(session=session), code='c', state='state-value')
    assert err.value.status_code == 503
    assert session == {'oauth_state': 'state-value'}
    monkeypatch.setenv('YESTERBOX_FRONTEND_URL', 'https://app.example.com/')
    assert web_auth._frontend_redirect_url() == 'https://app.example.com/'


def test_development_redirect_default_is_local(monkeypatch):
    from api import web_auth
    monkeypatch.delenv('YESTERBOX_ENV', raising=False)
    monkeypatch.delenv('YESTERBOX_FRONTEND_URL', raising=False)
    assert web_auth._frontend_redirect_url() == 'http://127.0.0.1:5173/'
