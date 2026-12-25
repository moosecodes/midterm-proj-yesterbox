"""Pure offline checks of the single-domain deployment configuration."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = (ROOT / 'deploy/compose.production.yaml').read_text()


def test_web_serves_spa_and_proxies_auth_api():
    caddy = (ROOT / 'deploy/web.Caddyfile').read_text()
    assert '/auth/*' in caddy and '/api/*' in caddy
    assert 'try_files {path} /index.html' in caddy
    assert 'file_server' in caddy
    assert 'reverse_proxy api:8000' in caddy
    assert 'image: yesterbox-web:production' in COMPOSE
    assert 'build:' not in COMPOSE  # images are built in CI, never on the server
    assert "'8000:8000'" not in COMPOSE
    assert "--forwarded-allow-ips '*'" not in COMPOSE
    assert 'ipv4_address: 172.30.77.11' in COMPOSE
    assert '172.30.77.0/24' in COMPOSE


def test_web_is_plain_http_on_loopback_and_keeps_security_headers():
    caddy = (ROOT / 'deploy/web.Caddyfile').read_text()
    assert 'auto_https off' in caddy and ':80 {' in caddy
    assert "'127.0.0.1:8080:80'" in COMPOSE
    for header in ('Strict-Transport-Security', 'X-Content-Type-Options', 'Referrer-Policy', '-Server'):
        assert header in caddy
    assert 'encode zstd gzip' in caddy
    # The edge belongs to droplet-edge now; the web config must not import other sites.
    assert 'import /etc/caddy/sites' not in caddy


def test_web_passes_the_real_client_to_the_api():
    caddy = (ROOT / 'deploy/web.Caddyfile').read_text()
    assert 'trusted_proxies static private_ranges' in caddy
    assert 'trusted_proxies_strict' in caddy
    assert 'header_up X-Forwarded-For {client_ip}' in caddy


def test_edge_site_file_names_the_domain_and_targets_web():
    site = (ROOT / 'deploy/yesterbox.caddy').read_text()
    assert 'yesterbox.moosecodes.net {' in site
    assert 'reverse_proxy 127.0.0.1:8080' in site
    assert '{$' not in site  # the droplet edge has no Yesterbox environment


def test_yesterbox_no_longer_runs_the_edge():
    assert not (ROOT / 'deploy/Caddyfile').exists()
    assert not (ROOT / 'deploy/Dockerfile.edge').exists()
    for gone in ('edge:', "'80:80'", "'443:443'", 'caddy-data', 'caddy-config',
                 '/opt/caddy-sites', 'ipv4_address: 172.30.77.10'):
        assert gone not in COMPOSE
    assert '--forwarded-allow-ips 172.30.77.11"' in COMPOSE
    # The other apps still publish on this network's gateway.
    assert '172.30.77.0/24' in COMPOSE


def test_web_image_requires_reproducible_frontend_build_and_pins_caddy():
    dockerfile = (ROOT / 'deploy/Dockerfile.web').read_text()
    assert 'npm ci' in dockerfile
    assert 'RUN npm run build' in dockerfile
    assert 'COPY --from=frontend-build' in dockerfile
    assert 'COPY deploy/web.Caddyfile /etc/caddy/Caddyfile' in dockerfile
    assert 'FROM caddy:2.10.2-alpine' in dockerfile


def test_page_is_revalidated_and_only_built_assets_are_cached():
    caddy = (ROOT / 'deploy/web.Caddyfile').read_text()
    assert 'header ?Cache-Control "no-cache"' in caddy
    assert 'header @built Cache-Control "public, max-age=31536000, immutable"' in caddy
    assert 'path /assets/*\n            file\n' in caddy  # a missing asset is not cached
