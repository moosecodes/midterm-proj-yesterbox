"""Fail-closed checks for Yesterbox production configuration; never prints secrets."""
import os
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit


def check_production_config(env=None):
    env = os.environ if env is None else env
    issues = []
    if env.get('YESTERBOX_ENV') != 'production':
        issues.append('YESTERBOX_ENV must equal production')
    if env.get('YESTERBOX_MULTIUSER') != '1':
        issues.append('Multi-user mode is required')
    if env.get('OAUTHLIB_INSECURE_TRANSPORT'):
        issues.append('Insecure OAuth transport override must be unset')
    if env.get('OAUTHLIB_RELAX_TOKEN_SCOPE'):
        issues.append('OAuth scope relaxation must be unset')
    if env.get('YESTERBOX_COOKIE_SECURE') != '1':
        issues.append('Secure cookies must be required')
    uri = env.get('YESTERBOX_GOOGLE_REDIRECT_URI', '')
    parsed = urlsplit(uri)
    if parsed.scheme != 'https' or not parsed.netloc or parsed.username or parsed.password or parsed.fragment:
        issues.append('A valid HTTPS Google redirect URI is required')
    if len(env.get('YESTERBOX_SESSION_SECRET', '')) < 48:
        issues.append('Session secret must be at least 48 characters')
    key = env.get('YESTERBOX_TOKEN_ENCRYPTION_KEY', '')
    try:
        from cryptography.fernet import Fernet
        Fernet(key.encode())
    except (ValueError, TypeError, ImportError):
        issues.append('Valid Fernet credential encryption key required')
    if env.get('YESTERBOX_AI_QUOTAS_REQUIRED') != '1':
        issues.append('AI quotas must be required in production')
    rates = {}
    for field in ('YESTERBOX_AI_DAILY_USD', 'YESTERBOX_AI_MONTHLY_USD',
                  'YESTERBOX_PRICE_INPUT_PER_1M_USD', 'YESTERBOX_PRICE_OUTPUT_PER_1M_USD'):
        try:
            value = Decimal(env.get(field, ''))
            if not value.is_finite() or value <= 0:
                raise InvalidOperation
            rates[field] = value
        except (InvalidOperation, ValueError, TypeError):
            issues.append(f'{field} must be a positive finite amount')
    if (rates.get('YESTERBOX_AI_DAILY_USD') is not None
            and rates.get('YESTERBOX_AI_MONTHLY_USD') is not None
            and rates['YESTERBOX_AI_DAILY_USD'] > rates['YESTERBOX_AI_MONTHLY_USD']):
        issues.append('Daily AI budget cannot exceed monthly budget')
    # The prices above are entered for one model. Refuse to start if the model
    # in use is not the model those prices describe.
    from yesterbox_model import configured_model
    model = configured_model(env)
    if env.get('YESTERBOX_PRICED_MODEL') != model:
        issues.append(f'YESTERBOX_PRICED_MODEL must equal the configured model ({model}); '
                      'update it together with both price settings')
    for field in ('YESTERBOX_JOBS_DB', 'YESTERBOX_ACCOUNTS_DB',
                  'YESTERBOX_USAGE_DB', 'YESTERBOX_DRAFT_LEDGER_DB',
                  'YESTERBOX_SESSIONS_DB', 'YESTERBOX_OAUTH_STATE_DB',
                  'YESTERBOX_SECURITY_DB', 'YESTERBOX_WORKER_STATE_DB'):

        path = env.get(field)
        if not path or path == ':memory:' or not Path(path).is_absolute() or not Path(path).is_relative_to('/app/.yesterbox_cache'):
            issues.append(f'{field} must be an absolute path under /app/.yesterbox_cache')
    return issues


def main():
    issues = check_production_config()
    if issues:
        for issue in issues:
            print('FAIL:', issue)
        return 1
    print('Production environment preflight: PASS (configuration only; not a security certification)')
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
