"""Fail-closed checks for Yesterbox production configuration; never prints secrets."""
import os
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
    for field in ('YESTERBOX_JOBS_DB', 'YESTERBOX_ACCOUNTS_DB'):
        path = env.get(field)
        if not path or path == ':memory:':
            issues.append(f'{field} must be a persistent path')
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
