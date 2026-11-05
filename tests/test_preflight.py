from cryptography.fernet import Fernet
from api.preflight import check_production_config


def good_env():
    return {'YESTERBOX_ENV':'production', 'YESTERBOX_MULTIUSER':'1',
            'YESTERBOX_COOKIE_SECURE':'1', 'YESTERBOX_GOOGLE_REDIRECT_URI':'https://app.example.com/auth/callback',
            'YESTERBOX_SESSION_SECRET':'s'*64, 'YESTERBOX_TOKEN_ENCRYPTION_KEY':Fernet.generate_key().decode(),
            'YESTERBOX_JOBS_DB':'/app/.yesterbox_cache/jobs.sqlite3', 'YESTERBOX_ACCOUNTS_DB':'/app/.yesterbox_cache/accounts.sqlite3',
            'YESTERBOX_AI_QUOTAS_REQUIRED':'1', 'YESTERBOX_AI_DAILY_USD':'0.25', 'YESTERBOX_AI_MONTHLY_USD':'5',
            'YESTERBOX_PRICED_MODEL':'gpt-4o-mini', 'YESTERBOX_PRICE_INPUT_PER_1M_USD':'0.15',
            'YESTERBOX_PRICE_OUTPUT_PER_1M_USD':'0.60',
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
