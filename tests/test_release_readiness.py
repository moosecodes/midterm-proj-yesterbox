from pathlib import Path
from tools.release_readiness import REQUIRED, check, main


def test_preflight_rejects_missing_production_assets(tmp_path, capsys):
    assert 'deploy/Caddyfile' in check(tmp_path)
    assert main(['--root', str(tmp_path)]) == 2
    assert 'BLOCKED' in capsys.readouterr().out


def test_preflight_accepts_complete_synthetic_checkout(tmp_path, capsys):
    for rel in REQUIRED:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('synthetic test fixture')
    assert not check(tmp_path)
    assert main(['--root', str(tmp_path)]) == 0
    assert 'SOURCE FILES PRESENT' in capsys.readouterr().out
