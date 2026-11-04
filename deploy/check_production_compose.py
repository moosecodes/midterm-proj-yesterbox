"""Offline guardrail checks for the Step 9H deployment template.

These checks do not replace a real deployment security review.
"""
import re

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / 'deploy' / 'compose.production.yaml'
CADDY = ROOT / 'deploy' / 'Caddyfile'

def check_template(compose: str, caddy: str) -> list[str]:
    issues = []

    # Verify required production security settings.
    required_settings = (
        'YESTERBOX_ENV: production',
        "YESTERBOX_COOKIE_SECURE: '1'",
        'api.preflight',
        'healthcheck:',
        'yesterbox-data:/app/.yesterbox_cache',
    )

    for required in required_settings:
        if required not in compose:
            issues.append(f'Missing safety setting: {required}')

    # Prevent direct exposure of FastAPI on port 8000.
    # Static check only; not a complete YAML or port exposure audit.
    for binding in ('8000:8000', "'8000:8000'", '"8000:8000"'):
        if binding in compose:
            issues.append('API must not publish port 8000')

    # Verify Caddy reverse proxy and domain configuration.
    if 'reverse_proxy api:8000' not in caddy:
        issues.append('HTTPS proxy upstream missing')

    if '{$YESTERBOX_DOMAIN}' not in caddy:
        issues.append('Caddy must be configured with an explicit domain')

    # Verify Uvicorn trusts only Caddy's configured private IP.
    # These checks must execute independently of the Caddy checks above.
    proxy_matches = re.findall(
        r'--forwarded-allow-ips\s+([^\s"\'\]]+)',
        compose,
    )

    caddy_matches = re.findall(
        r'^\s+ipv4_address:\s*([0-9.]+)\s*$',
        compose,
        flags=re.MULTILINE,
    )

    if (
        len(proxy_matches) != 1
        or len(caddy_matches) != 1
        or proxy_matches[0] == '*'
        or proxy_matches[0] != caddy_matches[0]
    ):
        issues.append('Review trusted proxy forwarding configuration')

    return issues



def main() -> int:
    problems = check_template(COMPOSE.read_text(), CADDY.read_text())
    if problems:
        for problem in problems:
            print('FAIL:', problem)
        return 1
    print('Template guardrails: PASS (static checks only)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
