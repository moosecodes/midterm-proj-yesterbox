"""Conservative offline production-readiness audit for Yesterbox.

Does NOT contact services, start containers, print secrets, or modify files.
Returns exit code 1 for blocking risks. Intended to supplement human review.
"""
from __future__ import annotations

import argparse
import os
import re
import stat
from pathlib import Path
from urllib.parse import urlsplit

REQUIRED = (
    "YESTERBOX_DOMAIN", "YESTERBOX_GOOGLE_REDIRECT_URI",
    "YESTERBOX_SESSION_SECRET", "YESTERBOX_TOKEN_ENCRYPTION_KEY",
    "OPENAI_API_KEY", "YESTERBOX_AUDIT_SALT",
    "YESTERBOX_WEB_CREDENTIALS_FILE",
)


def load_dotenv(path: Path) -> dict[str, str]:
    """Small dotenv subset. Never eval/expand shell expressions."""
    vals = {}
    for lineno, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('export '):
            line = line[7:].strip()
        if '=' not in line:
            raise ValueError(f"Invalid environment-file entry at line {lineno}")
        key, value = line.split('=', 1)
        key = key.strip()
        if not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*', key):
            raise ValueError(f"Invalid environment variable name at line {lineno}")
        value = value.strip()
        if value[:1] in ('"', "'") and value[-1:] == value[:1] and len(value) >= 2:
            value = value[1:-1]
        vals[key] = value
    return vals


def check_config(values: dict[str, str], *, credential_file_exists=None) -> list[str]:
    problems = []
    for key in REQUIRED:
        if not values.get(key) or values[key].startswith('REPLACE_'):
            problems.append(f"Missing or placeholder: {key}")

    domain = values.get('YESTERBOX_DOMAIN', '').strip().lower()
    if not domain or domain.startswith('localhost') or domain.startswith('127.') or '.' not in domain or '://' in domain or '/' in domain:
        problems.append('YESTERBOX_DOMAIN must be a real hostname (not localhost or a URL)')
    url = values.get('YESTERBOX_GOOGLE_REDIRECT_URI', '')
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or parsed.netloc != domain or parsed.path != '/auth/callback' or parsed.query or parsed.fragment:
        problems.append('Google redirect URI must equal https://<domain>/auth/callback')

    if len(values.get('YESTERBOX_SESSION_SECRET', '')) < 48:
        problems.append('Session secret must be at least 48 characters (matches api.preflight)')
    if len(values.get('YESTERBOX_AUDIT_SALT', '')) < 32:
        problems.append('Audit salt should be a stable, private value of at least 32 characters')
    key = values.get('YESTERBOX_TOKEN_ENCRYPTION_KEY', '')
    try:
        from base64 import urlsafe_b64decode
        decoded = urlsafe_b64decode(key.encode('ascii'))
        if len(decoded) != 32 or len(key) != 44:
            raise ValueError('not a Fernet key')
    except (ValueError, UnicodeError, TypeError):
        # This check intentionally tests key shape, not cryptographic origin.
        problems.append('Token encryption key is not a valid Fernet-format key')

    for flag in ('YESTERBOX_MULTIUSER', 'YESTERBOX_COOKIE_SECURE'):
        if values.get(flag) not in (None, '1'):
            problems.append(f'{flag} must be 1 for production')
    if values.get('YESTERBOX_ENV') not in (None, 'production'):
        problems.append('YESTERBOX_ENV must be production')
    if values.get('OAUTHLIB_INSECURE_TRANSPORT') == '1':
        problems.append('OAUTHLIB_INSECURE_TRANSPORT must not be enabled')

    cred = values.get('YESTERBOX_WEB_CREDENTIALS_FILE', '')
    if cred and not Path(cred).is_absolute():
        problems.append('Web OAuth credentials file path must be absolute')
    if cred and credential_file_exists is not None and not credential_file_exists(Path(cred)):
        problems.append('Web OAuth credentials file does not exist at configured path')
    return sorted(set(problems))


def check_sources(root: Path) -> list[str]:
    problems = []
    compose_file = root / 'deploy/compose.production.yaml'
    caddy_file = root / 'deploy/web.Caddyfile'
    auth_file = root / 'api/web_auth.py'
    frontend = root / 'frontend'
    if not compose_file.is_file():
        problems.append('No production Compose file: deploy/compose.production.yaml')
    else:
        compose = compose_file.read_text()
        if 'api.preflight' not in compose:
            problems.append('Production Compose does not run API preflight')
        if 'yesterbox-data:/app/.yesterbox_cache' not in compose:
            problems.append('Production Compose missing persistent API/worker data volume')
        if re.search(r"(?:^|\s)[\"']?8000:8000[\"']?", compose):
            problems.append('Production Compose publishes backend port 8000')
        if '--forwarded-allow-ips' in compose and re.search(r"--forwarded-allow-ips\s+['\"]?\*", compose):
            problems.append('Proxy header trust is wildcard (*) — restrict to trusted proxy address(es) before deployment')
    if not caddy_file.is_file():
        problems.append('No Caddyfile in deploy/web.Caddyfile')
    else:
        caddy = caddy_file.read_text()
        if 'reverse_proxy api:8000' in caddy and not re.search(r'file_server|reverse_proxy\s+frontend:', caddy):
            problems.append('Caddy proxies only the API; React frontend is not served')
    if not frontend.is_dir():
        problems.append('Frontend directory not present; cannot verify web app packaging')
    if not auth_file.is_file():
        problems.append('api/web_auth.py not provided; cannot inspect OAuth post-login redirect')
    else:
        auth = auth_file.read_text()
        if re.search(r'return RedirectResponse\s*\(\s*url\s*=\s*["\']http://(?:127\.0\.0\.1|localhost):5173', auth):
            problems.append('OAuth success redirect is hardcoded to local Vite port 5173')
        elif '127.0.0.1:5173' in auth and 'url="http://127.0.0.1:5173/"' in auth:
            problems.append('OAuth success redirect is hardcoded to local Vite port 5173')
    return sorted(set(problems))


def audit(root: Path, env_file: Path | None) -> list[str]:
    problems = check_sources(root)
    if env_file is None:
        problems.append('No production env file supplied; secret/config checks not performed')
    elif not env_file.is_file():
        problems.append('Production environment file not found')
    else:
        if os.name == 'posix' and (env_file.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO)):
            problems.append('Production env file is accessible to group/others; chmod 600')
        try:
            vals = load_dotenv(env_file)
            problems += check_config(vals, credential_file_exists=lambda p: p.is_file())
        except ValueError as exc:
            problems.append(str(exc))
    return sorted(set(problems))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--env-file', type=Path, help='Untracked production env file; never printed')
    args = parser.parse_args()
    findings = audit(args.root, args.env_file)
    if findings:
        print(f'NOT READY: {len(findings)} finding(s) (static/offline audit)')
        for item in findings:
            print(f' - {item}')
        return 1
    print('STATIC READINESS CHECKS PASS. Manual security review, HTTPS/OAuth checks, and backup restore drills are STILL required.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
