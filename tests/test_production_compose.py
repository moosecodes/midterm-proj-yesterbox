from deploy.check_production_compose import CADDY, COMPOSE, check_template


def test_template_meets_static_guardrails():
    assert check_template(COMPOSE.read_text(), CADDY.read_text()) == []


def test_rejects_published_api_port():
    text = COMPOSE.read_text() + "\nports: ['8000:8000']\n"
    assert 'API must not publish port 8000' in check_template(text, CADDY.read_text())


def test_rejects_missing_reverse_proxy():
    assert 'HTTPS proxy upstream missing' in check_template(COMPOSE.read_text(), '')
