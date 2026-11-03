"""Step 10E ledger: offline, account isolated, persistent duplicate guard."""
import pytest
from api import draft_ledger as ledger


@pytest.fixture(autouse=True)
def database(monkeypatch, tmp_path):
    monkeypatch.setenv('YESTERBOX_DRAFT_LEDGER_DB', str(tmp_path / 'drafts.sqlite3'))


def test_reservation_is_durable_and_account_scoped():
    op = ledger.reserve('user-1', 'thread-x', 'message-a')
    assert isinstance(op, str) and op
    assert ledger.reserve('user-1', 'thread-x', 'message-a') is None
    assert ledger.get('user-1', 'thread-x')['status'] == 'pending'
    assert ledger.get('user-2', 'thread-x') is None
    assert ledger.reserve('user-2', 'thread-x', 'message-b') is not None


def test_approval_history_stores_no_email_body():
    op = ledger.reserve('user-1', 'thread-x', 'message-a')
    ledger.mark_saved('user-1', 'thread-x', op, 'draft-123')
    history = ledger.recent('user-1')
    assert len(history) == 1
    assert history[0]['status'] == 'saved'
    assert history[0]['draft_id'] == 'draft-123'
    assert 'body' not in history[0]
    assert ledger.recent('another-user') == []
    assert ledger.reserve('user-1', 'thread-x', 'message-a') is None


def test_uncertain_result_remains_blocked():
    op = ledger.reserve('user-1', 'thread-x', 'message-a')
    ledger.mark_uncertain('user-1', 'thread-x', op)
    assert ledger.get('user-1', 'thread-x')['status'] == 'uncertain'
    assert ledger.reserve('user-1', 'thread-x', 'message-a') is None


def test_incorrect_operation_cannot_mark_another_approval():
    ledger.reserve('user-1', 'thread-x', 'message-a')
    with pytest.raises(RuntimeError):
        ledger.mark_saved('user-1', 'thread-x', 'incorrect', 'draft')
