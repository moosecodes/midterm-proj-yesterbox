"""Offline guardrail checks for the Step 9H deployment template.

These checks do not replace a real deployment security review.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / 'deploy' / 'compose.production.yaml'
CADDY = ROOT / 'deploy' / 'Caddyfile'


def check_template(compose: str, caddy: str) -> list[str]:
    issues = []
    for required in ('YESTERBOX_ENV: production', "YESTERBOX_COOKIE_SECURE: '1'", 'api.preflight', 'healthcheck:', 'yesterbox-data:/app/.yesterbox_cache'):
        if required not in compose:
            issues.append(f'Missing safety setting: {required}')
    # Static conservative check, not a YAML parser or port exposure audit.
    for binding in ('8000:8000', "'8000:8000'", '"8000:8000"'):
        if binding in compose:
            issues.append('API must not publish port 8000')
    if 'reverse_proxy api:8000' not in caddy:
        issues.append('HTTPS proxy upstream missing')
    if '{$YESTERBOX_DOMAIN}' not in caddy:
        issues.append('Caddy must be configured with an explicit domain')
    if 'forwarded-allow-ips' in compose and "'*'" not in compose:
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
