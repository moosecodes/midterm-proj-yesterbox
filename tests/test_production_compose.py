from deploy.check_production_compose import CADDY, COMPOSE, check_template


def test_template_meets_static_guardrails():
    assert check_template(COMPOSE.read_text(), CADDY.read_text()) == []


def test_rejects_published_api_port():
    text = COMPOSE.read_text() + "\nports: ['8000:8000']\n"
    assert 'API must not publish port 8000' in check_template(text, CADDY.read_text())


def test_rejects_missing_reverse_proxy():
    assert 'HTTPS proxy upstream missing' in check_template(COMPOSE.read_text(), '')

def test_rejects_wildcard_proxy_trust():
    compose = COMPOSE.read_text().replace(
        '--forwarded-allow-ips 172.30.77.10',
        '--forwarded-allow-ips *',
    )

    assert (
        'Review trusted proxy forwarding configuration'
        in check_template(compose, CADDY.read_text())
    )


def test_rejects_mismatched_proxy_ip():
    compose = COMPOSE.read_text().replace(
        '--forwarded-allow-ips 172.30.77.10',
        '--forwarded-allow-ips 172.30.77.99',
    )

    assert (
        'Review trusted proxy forwarding configuration'
        in check_template(compose, CADDY.read_text())
    )
    
