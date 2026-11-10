"""No Gmail, OpenAI, or production files accessed by these tests."""
import json
import os
import sqlite3
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pytest
from tools import backup_sqlite as bs
from tools import deletion_registry as dr


def empty_registry(tmp_path):
    path = tmp_path / 'separate-deletion-registry' / 'registry.sqlite3'
    db = dr._connect_for_write(path)
    db.close()
    return path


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
    restore = bs.stage_restore(target, tmp_path / 'recovered', deletion_registry=empty_registry(tmp_path))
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
        bs.stage_restore(snapshot, tmp_path / 'restore', deletion_registry=empty_registry(tmp_path))
    assert not (tmp_path / 'restore').exists()


def test_existing_restore_destination_never_overwritten(tmp_path):
    snapshot = bs.create_backup(tmp_path / 'archives', env=env_with_dbs(tmp_path))
    dest = tmp_path / 'restore'
    dest.mkdir()
    (dest / 'sentinel').write_text('must not change')
    with pytest.raises(FileExistsError):
        bs.stage_restore(snapshot, dest, deletion_registry=empty_registry(tmp_path))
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


def setup_account_schema(path, active_ids=(), tombstones=()):
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE users (id TEXT PRIMARY KEY, google_sub TEXT, deletion_state TEXT)')
        db.execute('CREATE TABLE google_credentials (user_id TEXT PRIMARY KEY, encrypted_json BLOB)')
        db.execute('CREATE TABLE deleted_account_ids (user_id TEXT PRIMARY KEY, deleted_at INTEGER)')
        for uid in active_ids:
            db.execute('INSERT INTO users VALUES (?,?,?)', (uid, uid + '-sub', 'active'))
            db.execute('INSERT INTO google_credentials VALUES (?,?)', (uid, b'test'))
        for uid in tombstones:
            db.execute('INSERT INTO deleted_account_ids VALUES (?,?)', (uid, 123))


def test_restore_requires_existing_independent_registry(tmp_path):
    env = env_with_dbs(tmp_path)
    snapshot = bs.create_backup(tmp_path / 'archives', env=env)
    missing = tmp_path / 'nonexistent-registry' / 'registry.sqlite3'
    with pytest.raises(FileNotFoundError, match='registry'):
        bs.stage_restore(snapshot, tmp_path / 'restore', deletion_registry=missing)
    assert not (tmp_path / 'restore').exists()


def test_old_backup_cannot_resurrect_deleted_user(tmp_path):
    env = env_with_dbs(tmp_path, ('accounts', 'jobs'))
    accounts = Path(env['YESTERBOX_ACCOUNTS_DB'])
    accounts.unlink()
    setup_account_schema(accounts, active_ids=['user-a', 'user-b'])
    jobs_path = Path(env['YESTERBOX_JOBS_DB'])
    jobs_path.unlink()
    with sqlite3.connect(jobs_path) as db:
        db.execute('CREATE TABLE jobs (owner_id TEXT, value TEXT)')
        db.executemany('INSERT INTO jobs VALUES (?,?)', [('user-a','secret'), ('user-b','safe')])
    old = bs.create_backup(tmp_path / 'archives', env=env)
    reg = empty_registry(tmp_path)
    dr.record_deleted_id('user-a', registry=reg)
    with pytest.raises(ValueError, match='tombstones'):
        bs.stage_restore(old, tmp_path / 'staged-old', deletion_registry=reg)
    assert not (tmp_path / 'staged-old').exists()


def test_restore_rejects_orphaned_deleted_owner_rows(tmp_path):
    env = env_with_dbs(tmp_path, ('accounts', 'jobs'))
    accounts = Path(env['YESTERBOX_ACCOUNTS_DB'])
    accounts.unlink()
    setup_account_schema(accounts, active_ids=['user-b'], tombstones=['user-a'])
    jobs_path = Path(env['YESTERBOX_JOBS_DB'])
    jobs_path.unlink()
    with sqlite3.connect(jobs_path) as db:
        db.execute('CREATE TABLE jobs (owner_id TEXT, value TEXT)')
        db.execute("INSERT INTO jobs VALUES ('user-a','orphaned personal data')")
    snapshot = bs.create_backup(tmp_path / 'archives', env=env)
    reg = empty_registry(tmp_path)
    dr.record_deleted_id('user-a', registry=reg)
    with pytest.raises(ValueError, match='resurrect deleted account data'):
        bs.stage_restore(snapshot, tmp_path / 'bad-restore', deletion_registry=reg)


def test_clean_post_deletion_backup_may_be_staged(tmp_path):
    env = env_with_dbs(tmp_path, ('accounts', 'jobs'))
    accounts = Path(env['YESTERBOX_ACCOUNTS_DB'])
    accounts.unlink()
    setup_account_schema(accounts, active_ids=['user-b'], tombstones=['user-a'])
    jobs_path = Path(env['YESTERBOX_JOBS_DB'])
    jobs_path.unlink()
    with sqlite3.connect(jobs_path) as db:
        db.execute('CREATE TABLE jobs (owner_id TEXT, value TEXT)')
        db.execute("INSERT INTO jobs VALUES ('user-b','safe')")
    snapshot = bs.create_backup(tmp_path / 'archives', env=env)
    reg = empty_registry(tmp_path)
    dr.record_deleted_id('user-a', registry=reg)
    dest = bs.stage_restore(snapshot, tmp_path / 'good-restore', deletion_registry=reg)
    assert dest.exists()
    assert bs.verify_backup(dest)['databases']['accounts']


def test_seed_registry_from_existing_account_tombstones(tmp_path):
    current = tmp_path / 'live' / 'accounts.sqlite3'
    setup_account_schema(current, active_ids=['user-b'], tombstones=['user-a'])
    reg = tmp_path / 'separate-registry' / 'registry.sqlite3'
    assert dr.seed_from_current_accounts(current, registry=reg) == 1
    assert dr.deleted_ids(registry=reg) == {'user-a'}
    assert (reg.stat().st_mode & 0o077) == 0
    assert dr.seed_from_current_accounts(current, registry=reg) == 1


def test_local_retention_age_keeps_newest_and_recent_snapshots(tmp_path):
    env = env_with_dbs(tmp_path, ('jobs',))
    base = datetime(2026, 11, 1, tzinfo=timezone.utc)
    root = tmp_path / 'archives'
    first = bs.create_backup(root, env=env, now=base)
    second = bs.create_backup(root, env=env, now=base + timedelta(days=5))
    newest = bs.create_backup(root, env=env, now=base + timedelta(days=10), keep=1, max_age_days=7)
    assert not first.exists() and second.exists() and newest.exists()


def test_restore_rejects_missing_accounts_when_registry_has_deletions(tmp_path):
    env = env_with_dbs(tmp_path, ('jobs',))
    snap = bs.create_backup(tmp_path / 'archives', env=env)
    reg = empty_registry(tmp_path)
    dr.record_deleted_id('deleted-user', registry=reg)
    with pytest.raises(ValueError, match='lacks accounts database'):
        bs.stage_restore(snap, tmp_path / 'restore', deletion_registry=reg)


def test_malformed_registry_fails_closed(tmp_path):
    env = env_with_dbs(tmp_path, ('jobs',))
    snap = bs.create_backup(tmp_path / 'archives', env=env)
    reg = tmp_path / 'registry.sqlite3'
    reg.write_bytes(b'not a database')
    reg.chmod(0o600)
    with pytest.raises(sqlite3.DatabaseError):
        bs.stage_restore(snap, tmp_path / 'restore', deletion_registry=reg)
