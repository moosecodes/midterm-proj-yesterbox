"""Offline guardrail checks for the Step 9H deployment template.

These checks do not replace a real deployment security review.
"""
import re

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / 'deploy' / 'compose.production.yaml'
CADDY = ROOT / 'deploy' / 'web.Caddyfile'
EDGE_SITE = ROOT / 'deploy' / 'yesterbox.caddy'
WEB_PORT = '127.0.0.1:8080:80'

def check_template(compose: str, caddy: str, edge_site: str | None = None) -> list[str]:
    if edge_site is None:
        edge_site = EDGE_SITE.read_text()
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

    # Verify the web service's Caddy proxies the API.
    if 'reverse_proxy api:8000' not in caddy:
        issues.append('HTTPS proxy upstream missing')

    # The web service is plain HTTP behind the droplet edge, published on
    # loopback only; the edge, not Yesterbox, owns TLS and ports 80/443.
    if 'auto_https off' not in caddy:
        issues.append('Web Caddy must not manage certificates (auto_https off)')

    if 'trusted_proxies static private_ranges' not in caddy:
        issues.append('Web Caddy must trust the edge for X-Forwarded-* headers')

    # Ports 80/443 belong to the droplet edge, not to Yesterbox.
    for public in ('80', '443'):
        if re.search(rf"^\s*-\s*['\"]?(?:[0-9.]+:)?{public}:{public}['\"]?\s*$", compose, flags=re.MULTILINE):
            issues.append(f'Yesterbox must not publish port {public}')

    if f"'{WEB_PORT}'" not in compose:
        issues.append(f'Web service must publish only {WEB_PORT}')

    for binding in re.findall(r"^\s*-\s*['\"]?([0-9.:]*8080:80)['\"]?\s*$", compose, flags=re.MULTILINE):
        if binding != WEB_PORT:
            issues.append('Web service must not publish 8080 beyond loopback')

    # The edge has no YESTERBOX_DOMAIN: its site block names the domain and
    # proxies to the web service's loopback port.
    if not re.search(r'^[a-z0-9.-]+\.[a-z]+\s*\{', edge_site, flags=re.MULTILINE):
        issues.append('Edge site file must name a literal domain')

    if 'reverse_proxy 127.0.0.1:8080' not in edge_site:
        issues.append('Edge site file must proxy to 127.0.0.1:8080')

    # Verify Uvicorn trusts only the proxies' fixed private IPs.
    # These checks must execute independently of the Caddy checks above.
    proxy_matches = re.findall(
        r'--forwarded-allow-ips\s+([^\s"\'\]]+)',
        compose,
    )

    fixed_ips = set(re.findall(
        r'^\s+ipv4_address:\s*([0-9.]+)\s*$',
        compose,
        flags=re.MULTILINE,
    ))

    trusted = proxy_matches[0].split(',') if len(proxy_matches) == 1 else []
    if (
        not trusted
        or not fixed_ips
        or '*' in trusted
        or set(trusted) != fixed_ips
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
