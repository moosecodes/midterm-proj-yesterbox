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
        '--forwarded-allow-ips 172.30.77.11',
        '--forwarded-allow-ips *',
    )

    assert (
        'Review trusted proxy forwarding configuration'
        in check_template(compose, CADDY.read_text())
    )


def test_rejects_mismatched_proxy_ip():
    compose = COMPOSE.read_text().replace(
        '--forwarded-allow-ips 172.30.77.11',
        '--forwarded-allow-ips 172.30.77.99',
    )

    assert (
        'Review trusted proxy forwarding configuration'
        in check_template(compose, CADDY.read_text())
    )
    


def test_trusts_only_the_web_service():
    assert '--forwarded-allow-ips 172.30.77.11"' in COMPOSE.read_text()
    assert check_template(COMPOSE.read_text(), CADDY.read_text()) == []


def test_rejects_trusting_an_ip_no_proxy_holds():
    compose = COMPOSE.read_text().replace(
        '--forwarded-allow-ips 172.30.77.11',
        '--forwarded-allow-ips 172.30.77.11,172.30.77.1',
    )
    assert 'Review trusted proxy forwarding configuration' in check_template(compose, CADDY.read_text())


def test_rejects_web_published_beyond_loopback():
    compose = COMPOSE.read_text().replace("'127.0.0.1:8080:80'", "'8080:80'")
    issues = check_template(compose, CADDY.read_text())
    assert 'Web service must publish only 127.0.0.1:8080:80' in issues
    assert 'Web service must not publish 8080 beyond loopback' in issues


def test_rejects_web_caddy_that_manages_certificates():
    caddy = CADDY.read_text().replace('auto_https off', '')
    assert 'Web Caddy must not manage certificates (auto_https off)' in check_template(COMPOSE.read_text(), caddy)


def test_rejects_edge_site_without_literal_domain_or_web_upstream():
    issues = check_template(COMPOSE.read_text(), CADDY.read_text(), '{$YESTERBOX_DOMAIN} {\n    reverse_proxy api:8000\n}\n')
    assert 'Edge site file must name a literal domain' in issues
    assert 'Edge site file must proxy to 127.0.0.1:8080' in issues


def test_rejects_publishing_the_edge_ports():
    compose = COMPOSE.read_text().replace(
        "      - '127.0.0.1:8080:80'\n",
        "      - '127.0.0.1:8080:80'\n      - '80:80'\n      - '443:443'\n",
    )
    issues = check_template(compose, CADDY.read_text())
    assert 'Yesterbox must not publish port 80' in issues
    assert 'Yesterbox must not publish port 443' in issues
