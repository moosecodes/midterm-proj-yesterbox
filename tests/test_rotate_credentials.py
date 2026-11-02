import os
import sqlite3
from pathlib import Path
from cryptography.fernet import Fernet
from rotate_credentials import rotate


def test_success(tmp_path, monkeypatch):
    db = tmp_path / 'accounts.sqlite3'
    old = Fernet.generate_key()
    monkeypatch.setenv('YESTERBOX_TOKEN_ENCRYPTION_KEY', old.decode())
    with sqlite3.connect(db) as con:
        con.execute('CREATE TABLE google_credentials(user_id TEXT PRIMARY KEY, encrypted_json BLOB NOT NULL)')
        con.execute('INSERT INTO google_credentials VALUES (?,?)', ('abc', Fernet(old).encrypt(b'{"secret":"not logged"}')))
    key_file = tmp_path / 'keys' / 'new.key'
    rotate(db, key_file)
    new = Fernet(key_file.read_bytes().strip())
    with sqlite3.connect(db) as con:
        data = con.execute('SELECT encrypted_json FROM google_credentials').fetchone()[0]
    assert new.decrypt(data) == b'{"secret":"not logged"}'
    assert key_file.stat().st_mode & 0o077 == 0
    backups = list(tmp_path.glob('accounts.pre-rotation-*.sqlite3'))
    assert len(backups) == 1
    with sqlite3.connect(backups[0]) as con:
        saved = con.execute('SELECT encrypted_json FROM google_credentials').fetchone()[0]
    assert Fernet(old).decrypt(saved) == b'{"secret":"not logged"}'


def test_wrong_key_no_mutation(tmp_path, monkeypatch):
    db = tmp_path / 'accounts.sqlite3'
    actual = Fernet.generate_key()
    monkeypatch.setenv('YESTERBOX_TOKEN_ENCRYPTION_KEY', Fernet.generate_key().decode())
    with sqlite3.connect(db) as con:
        con.execute('CREATE TABLE google_credentials(user_id TEXT PRIMARY KEY, encrypted_json BLOB NOT NULL)')
        con.execute('INSERT INTO google_credentials VALUES (?,?)', ('abc', Fernet(actual).encrypt(b'hello')))
    import pytest
    with pytest.raises(RuntimeError, match='cannot decrypt'):
        rotate(db, tmp_path / 'new.key')
    assert not (tmp_path / 'new.key').exists()
    with sqlite3.connect(db) as con:
        assert Fernet(actual).decrypt(con.execute('SELECT encrypted_json FROM google_credentials').fetchone()[0]) == b'hello'
