"""Pure offline checks of Step 11D.1 deployment candidate and OAuth patcher."""
import ast
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
from patch_web_auth_11d1 import patch


def _sample():
    return '''import os
from fastapi import APIRouter, HTTPException
from fastapi.responses import RedirectResponse
router = APIRouter(prefix="/auth", tags=["web-auth"])
def callback():
    return RedirectResponse(
        url="http://127.0.0.1:5173/",
        status_code=303,
    )
'''


def _helper(patched):
    tree = ast.parse(patched)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_frontend_redirect_url')
    mod = ast.Module(body=[fn], type_ignores=[])
    from fastapi import HTTPException
    scope = {'os': os, 'HTTPException': HTTPException}
    exec(compile(mod, '<test helper>', 'exec'), scope)
    return scope['_frontend_redirect_url']


def test_patch_is_idempotent_and_preserves_callback():
    original = _sample()
    edited = patch(original)
    assert patch(edited) == edited
    assert 'url=_frontend_redirect_url()' in edited
    ast.parse(edited)


def test_patch_rejects_unknown_callback():
    import pytest
    with pytest.raises(ValueError):
        patch('router = APIRouter(prefix="/auth", tags=["web-auth"])')


def test_dev_default_is_local(monkeypatch):
    helper = _helper(patch(_sample()))
    monkeypatch.delenv('YESTERBOX_ENV', raising=False)
    monkeypatch.delenv('YESTERBOX_FRONTEND_URL', raising=False)
    assert helper() == 'http://127.0.0.1:5173/'


def test_production_rejects_mismatched_frontend(monkeypatch):
    from fastapi import HTTPException
    helper = _helper(patch(_sample()))
    monkeypatch.setenv('YESTERBOX_ENV', 'production')
    monkeypatch.setenv('YESTERBOX_GOOGLE_REDIRECT_URI', 'https://mail.example.org/auth/callback')
    for url in ('http://127.0.0.1:5173/', 'https://other.example.org/',
                'https://mail.example.org.evil.org/', 'https://mail.example.org/next',
                'https://mail.example.org/?next=https://evil.org'):
        monkeypatch.setenv('YESTERBOX_FRONTEND_URL', url)
        try:
            helper()
        except HTTPException as exc:
            assert exc.status_code == 503
        else:
            raise AssertionError(f'unsafe redirect accepted: {url}')
    monkeypatch.setenv('YESTERBOX_FRONTEND_URL', 'https://mail.example.org/')
    assert helper() == 'https://mail.example.org/'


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
