from cryptography.fernet import Fernet
from api.preflight import check_production_config


def good_env():
    return {'YESTERBOX_ENV':'production', 'YESTERBOX_MULTIUSER':'1',
            'YESTERBOX_COOKIE_SECURE':'1', 'YESTERBOX_GOOGLE_REDIRECT_URI':'https://app.example.com/auth/callback',
            'YESTERBOX_SESSION_SECRET':'s'*64, 'YESTERBOX_TOKEN_ENCRYPTION_KEY':Fernet.generate_key().decode(),
            'YESTERBOX_JOBS_DB':'/data/jobs.sqlite3', 'YESTERBOX_ACCOUNTS_DB':'/data/accounts.sqlite3'}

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
