"""Pure offline checks of the single-domain deployment configuration."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_edge_serves_spa_and_proxies_auth_api():
    caddy = (ROOT / 'deploy/Caddyfile').read_text()
    compose = (ROOT / 'deploy/compose.production.yaml').read_text()
    assert '/auth/*' in caddy and '/api/*' in caddy
    assert 'try_files {path} /index.html' in caddy
    assert 'file_server' in caddy
    assert 'reverse_proxy api:8000' in caddy
    assert 'Dockerfile.edge' in compose
    assert "'8000:8000'" not in compose
    assert "--forwarded-allow-ips '*'" not in compose
    assert '--forwarded-allow-ips 172.30.77.10' in compose
    assert 'ipv4_address: 172.30.77.10' in compose
    assert '172.30.77.0/24' in compose


def test_edge_image_requires_reproducible_frontend_build():
    dockerfile = (ROOT / 'deploy/Dockerfile.edge').read_text()
    assert 'npm ci' in dockerfile
    assert 'RUN npm run build' in dockerfile
    assert 'COPY --from=frontend-build' in dockerfile
