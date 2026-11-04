import base64
from pathlib import Path

from deploy.readiness_11d import check_config, check_sources, load_dotenv


def valid_config():
    return {
        'YESTERBOX_DOMAIN': 'mail.example.com',
        'YESTERBOX_GOOGLE_REDIRECT_URI': 'https://mail.example.com/auth/callback',
        'YESTERBOX_SESSION_SECRET': 's' * 48,
        'YESTERBOX_TOKEN_ENCRYPTION_KEY': base64.urlsafe_b64encode(b'k' * 32).decode(),
        'OPENAI_API_KEY': 'dummy-for-offline-test-only',
        'YESTERBOX_AUDIT_SALT': 'a' * 48,
        'YESTERBOX_WEB_CREDENTIALS_FILE': '/private/credentials-web.json',
        'YESTERBOX_MULTIUSER': '1',
        'YESTERBOX_COOKIE_SECURE': '1',
        'YESTERBOX_ENV': 'production',
    }


def test_config_valid_shape():
    assert check_config(valid_config(), credential_file_exists=lambda _: True) == []


def test_invalid_uri_and_secret_are_blockers():
    d = valid_config()
    d['YESTERBOX_GOOGLE_REDIRECT_URI'] = 'http://localhost:8000/auth/callback'
    d['YESTERBOX_TOKEN_ENCRYPTION_KEY'] = 'nope'
    d['YESTERBOX_SESSION_SECRET'] = 'short'
    issues = check_config(d, credential_file_exists=lambda _: True)
    assert any('redirect URI' in s for s in issues)
    assert any('Fernet' in s for s in issues)
    assert any('Session secret' in s for s in issues)


def test_secret_not_printed_in_findings():
    d = valid_config()
    d['OPENAI_API_KEY'] = ''
    assert any('OPENAI_API_KEY' in s for s in check_config(d, credential_file_exists=lambda _: True))


def test_hardcoded_frontend_and_oauth_detection(tmp_path):
    (tmp_path / 'deploy').mkdir()
    (tmp_path / 'api').mkdir()
    (tmp_path / 'frontend').mkdir()
    (tmp_path / 'deploy/compose.production.yaml').write_text('api.preflight\nyesterbox-data:/app/.yesterbox_cache\n--forwarded-allow-ips \'*\'')
    (tmp_path / 'deploy/Caddyfile').write_text('reverse_proxy api:8000')
    (tmp_path / 'api/web_auth.py').write_text('return RedirectResponse(\n url="http://127.0.0.1:5173/",\n status_code=303\n)')
    issues = check_sources(tmp_path)
    assert any('React frontend' in s for s in issues)
    assert any('OAuth success redirect' in s for s in issues)
    assert any('Proxy header trust' in s for s in issues)


def test_load_dotenv_does_not_evaluate_input(tmp_path):
    env = tmp_path / '.env.production.local'
    env.write_text('X=$(echo attack)\n# comment\nY="hello world"\n')
    assert load_dotenv(env) == {'X': '$(echo attack)', 'Y': 'hello world'}
