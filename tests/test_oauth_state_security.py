"""Offline single-use, timeout and concurrent callback protection."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile

import pytest
from api import oauth_state_store as states
from cryptography.fernet import Fernet


@pytest.fixture
def isolated(monkeypatch):
    with tempfile.TemporaryDirectory() as td:
        monkeypatch.setenv('YESTERBOX_OAUTH_STATE_DB', str(Path(td) / 'states.sqlite3'))
        monkeypatch.setenv('YESTERBOX_TOKEN_ENCRYPTION_KEY', Fernet.generate_key().decode())
        yield


def test_single_use(isolated):
    value = 'a' * 48
    states.register(value, nonce='n'*43, verifier='v'*64, now=100)
    assert states.consume(value, now=101) is not None
    assert states.consume(value, now=102) is None


def test_state_expires(isolated):
    value = 'b' * 48
    states.register(value, nonce='n'*43, verifier='v'*64, now=100)
    assert states.consume(value, now=100 + states.STATE_TTL_SECONDS) is None


def test_wrong_state_does_not_use_real_state(isolated):
    value = 'c' * 48
    states.register(value, nonce='n'*43, verifier='v'*64, now=100)
    assert states.consume('d' * 48, now=101) is None
    assert states.consume(value, now=101) is not None


def test_duplicate_concurrent_callback_only_one_wins(isolated):
    value = 'e' * 48
    states.register(value, nonce='n'*43, verifier='v'*64, now=100)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: states.consume(value, now=101), range(8)))
    assert sum(x is not None for x in results) == 1


def test_discard_cancels_pending_login(isolated):
    value = 'f' * 48
    states.register(value, nonce='n'*43, verifier='v'*64, now=100)
    states.discard(value)
    assert states.consume(value, now=101) is None


def test_rejects_invalid_state(isolated):
    with pytest.raises(ValueError):
        states.register('short', nonce='n'*43, verifier='v'*64, now=100)
    assert states.consume(None, now=100) is None
