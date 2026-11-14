"""No Gmail, OpenAI, or production files accessed by these tests."""
import sqlite3
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pytest
from tools import backup_sqlite as bs


def setup_db(path, value='hello'):
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE entries (value TEXT)')
        db.execute('INSERT INTO entries VALUES (?)', (value,))


def env_with_dbs(tmp_path, names=('jobs','accounts')):
    env = {}
    for name in names:
        var, filename = bs.DATABASES[name]
        source = tmp_path / 'live' / filename
        setup_db(source, name)
        env[var] = str(source)
    # Missing DBs are pointed at isolated nonexistent paths so real local data cannot be copied.
    for name, (var, filename) in bs.DATABASES.items():
        env.setdefault(var, str(tmp_path / 'absent' / filename))
    return env


def test_roundtrip_and_permissions(tmp_path):
    env = env_with_dbs(tmp_path)
    target = bs.create_backup(tmp_path / 'archives', env=env)
    manifest = bs.verify_backup(target)
    assert set(manifest['databases']) == {'jobs', 'accounts'}
    restore = bs.stage_restore(target, tmp_path / 'recovered')
    with sqlite3.connect(restore / 'accounts.sqlite3') as db:
        assert db.execute('SELECT value FROM entries').fetchone()[0] == 'accounts'
    assert (target.stat().st_mode & 0o077) == 0
    assert ((target / 'accounts.sqlite3').stat().st_mode & 0o077) == 0
    assert ((restore / 'accounts.sqlite3').stat().st_mode & 0o077) == 0


def test_wal_uncheckpointed_changes_are_captured(tmp_path):
    env = env_with_dbs(tmp_path, ('jobs',))
    path = Path(env['YESTERBOX_JOBS_DB'])
    with sqlite3.connect(path) as db:
        db.execute('PRAGMA journal_mode=WAL')
    writer = sqlite3.connect(path)
    try:
        writer.execute('PRAGMA wal_autocheckpoint=0')
        writer.execute("INSERT INTO entries VALUES ('recent')")
        writer.commit()
        snapshot = bs.create_backup(tmp_path / 'archives', env=env)
        with sqlite3.connect(snapshot / 'api_jobs.sqlite3') as db:
            assert db.execute('SELECT COUNT(*) FROM entries').fetchone()[0] == 2
    finally:
        writer.close()


def test_missing_required_db_fails_without_snapshot(tmp_path):
    env = env_with_dbs(tmp_path)
    with pytest.raises(FileNotFoundError):
        bs.create_backup(tmp_path / 'archives', env=env, require_all=True)
    assert not list((tmp_path / 'archives').iterdir())


def test_checksum_corruption_blocks_verification_and_restore(tmp_path):
    snapshot = bs.create_backup(tmp_path / 'archives', env=env_with_dbs(tmp_path))
    with (snapshot / 'api_jobs.sqlite3').open('ab') as file:
        file.write(b'extra')
    with pytest.raises(ValueError, match='checksum'):
        bs.verify_backup(snapshot)
    with pytest.raises(ValueError, match='checksum'):
        bs.stage_restore(snapshot, tmp_path / 'restore')
    assert not (tmp_path / 'restore').exists()


def test_existing_restore_destination_never_overwritten(tmp_path):
    snapshot = bs.create_backup(tmp_path / 'archives', env=env_with_dbs(tmp_path))
    dest = tmp_path / 'restore'
    dest.mkdir()
    (dest / 'sentinel').write_text('must not change')
    with pytest.raises(FileExistsError):
        bs.stage_restore(snapshot, dest)
    assert (dest / 'sentinel').read_text() == 'must not change'


def test_symlink_database_rejected(tmp_path):
    env = env_with_dbs(tmp_path, ('jobs',))
    link = tmp_path / 'linked.sqlite3'
    link.symlink_to(env['YESTERBOX_JOBS_DB'])
    env['YESTERBOX_JOBS_DB'] = str(link)
    with pytest.raises(ValueError, match='symlink'):
        bs.create_backup(tmp_path / 'archives', env=env)


def test_keep_retains_only_n_most_recent_snapshots(tmp_path):
    env = env_with_dbs(tmp_path, ('jobs',))
    base = datetime(2026, 11, 5, tzinfo=timezone.utc)
    root = tmp_path / 'archives'
    first = bs.create_backup(root, env=env, now=base)
    second = bs.create_backup(root, env=env, now=base + timedelta(seconds=1))
    unrelated = root / 'other-files'
    unrelated.mkdir()
    third = bs.create_backup(root, env=env, now=base + timedelta(seconds=2), keep=2)
    assert not first.exists()
    assert second.exists() and third.exists() and unrelated.exists()


def test_refuses_empty_or_live_cache_destination(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, 'CACHE', tmp_path / 'live')
    env = env_with_dbs(tmp_path, ('jobs',))
    with pytest.raises(ValueError, match='outside'):
        bs.create_backup(tmp_path / 'live' / 'backups', env=env)
    with pytest.raises(ValueError, match='No existing'):
        bs.create_backup(tmp_path / 'archives', env={var: str(tmp_path/'missing'/filename)
                    for var, filename in bs.DATABASES.values()})


def test_local_retention_age_keeps_newest_and_recent_snapshots(tmp_path):
    env = env_with_dbs(tmp_path, ('jobs',))
    base = datetime(2026, 11, 1, tzinfo=timezone.utc)
    root = tmp_path / 'archives'
    first = bs.create_backup(root, env=env, now=base)
    second = bs.create_backup(root, env=env, now=base + timedelta(days=5))
    newest = bs.create_backup(root, env=env, now=base + timedelta(days=10), keep=1, max_age_days=7)
    assert not first.exists() and second.exists() and newest.exists()
