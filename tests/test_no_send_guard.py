"""The no-send guard must cover every application module and fail loudly."""
from legacy import check_for_sending_code as guard


def test_repository_has_no_sending_calls_and_api_is_scanned():
    violations, scanned = guard.find_violations()
    assert violations == []
    assert scanned >= 30  # root modules plus the whole api package


def test_guard_detects_a_planted_send_call_in_any_module(tmp_path, monkeypatch):
    (tmp_path / 'api').mkdir()
    (tmp_path / 'ok.py').write_text('service.users().drafts().create(userId="me").execute()\n')
    (tmp_path / 'api' / 'new_module.py').write_text('x = 1\nservice.users().messages().send(userId="me")\n')
    violations, scanned = guard.find_violations(tmp_path)
    assert scanned == 2 and violations == ['api/new_module.py:2 - send()']
    monkeypatch.setattr(guard, 'find_violations', lambda: (violations, scanned))
    assert guard.main() == 1
