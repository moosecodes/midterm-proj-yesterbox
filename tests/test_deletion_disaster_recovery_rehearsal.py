"""Disaster recovery rehearsal: synthetic data, in-memory S3, never network.

Run alongside #3H version-history tests before any deletion-feature activation.
"""
from pathlib import Path
import sqlite3

import pytest

from tools import backup_sqlite as backups
from tools import deletion_registry as local_registry
from tools import offsite_deletion_registry as remote_registry
from test_offsite_deletion_registry import FakeS3


@pytest.fixture
def disaster_env(tmp_path, monkeypatch):
    # All paths are local pytest temp directories; remote is an in-memory fake.
    monkeypatch.delenv('YESTERBOX_ENV', raising=False)
    monkeypatch.setenv(remote_registry.BUCKET_ENV, 'synthetic-registry-bucket')
    monkeypatch.setenv(remote_registry.ENDPOINT_ENV, 'https://nyc3.digitaloceanspaces.com')
    fake = FakeS3()
    monkeypatch.setattr(remote_registry, '_client', lambda: fake)
    variables = {
        variable: str(tmp_path / 'absent' / filename)
        for variable, filename in backups.DATABASES.values()
    }
    accounts = tmp_path / 'data' / 'accounts.sqlite3'
    jobs = tmp_path / 'data' / 'api_jobs.sqlite3'
    accounts.parent.mkdir(parents=True)
    variables['YESTERBOX_ACCOUNTS_DB'] = str(accounts)
    variables['YESTERBOX_JOBS_DB'] = str(jobs)
    return fake, variables, accounts, jobs


def make_snapshot(tmp_path, variables, accounts, jobs, *, old):
    with sqlite3.connect(accounts) as db:
        db.execute('CREATE TABLE users (id TEXT PRIMARY KEY, deletion_state TEXT)')
        db.execute('CREATE TABLE google_credentials (user_id TEXT PRIMARY KEY)')
        db.execute('CREATE TABLE deleted_account_ids (user_id TEXT PRIMARY KEY, deleted_at INTEGER)')
        db.execute("INSERT INTO users VALUES ('other-user','active')")
        db.execute("INSERT INTO google_credentials VALUES ('other-user')")
        if old:
            db.execute("INSERT INTO users VALUES ('deleted-user','active')")
            db.execute("INSERT INTO google_credentials VALUES ('deleted-user')")
        else:
            db.execute("INSERT INTO deleted_account_ids VALUES ('deleted-user',123)")
    with sqlite3.connect(jobs) as db:
        db.execute('CREATE TABLE jobs (owner_id TEXT, result TEXT)')
        db.execute("INSERT INTO jobs VALUES ('other-user','keep')")
        if old:
            db.execute("INSERT INTO jobs VALUES ('deleted-user','private')")
    return backups.create_backup(tmp_path / 'snapshots', env=variables)


def fresh_registry(tmp_path, suffix):
    path = tmp_path / suffix / 'registry.sqlite3'
    with local_registry._connect_for_write(path):
        pass
    return path


def test_total_server_loss_rebuilds_registry_then_rejects_pre_deletion_snapshot(
    tmp_path, disaster_env,
):
    fake, variables, accounts, jobs = disaster_env
    old = make_snapshot(tmp_path, variables, accounts, jobs, old=True)
    # In a simulated original host, a deletion was remotely acknowledged.
    remote_registry.publish_deleted_id('deleted-user')
    # Simulate losing the entire host including its independent local registry.
    new_host_registry = fresh_registry(tmp_path, 'replacement-host')
    destination = tmp_path / 'restore-old'
    with pytest.raises(ValueError, match='tombstones'):
        backups.stage_restore(old, destination, deletion_registry=new_host_registry,
                              verify_offsite=True)
    assert local_registry.deleted_ids(registry=new_host_registry) == {'deleted-user'}
    assert not destination.exists()


def test_new_host_allows_only_clean_post_deletion_snapshot(tmp_path, disaster_env):
    fake, variables, accounts, jobs = disaster_env
    clean = make_snapshot(tmp_path, variables, accounts, jobs, old=False)
    remote_registry.publish_deleted_id('deleted-user')
    new_host_registry = fresh_registry(tmp_path, 'clean-replacement-host')
    staged = backups.stage_restore(clean, tmp_path / 'clean-restore',
                                   deletion_registry=new_host_registry,
                                   verify_offsite=True)
    assert local_registry.deleted_ids(registry=new_host_registry) == {'deleted-user'}
    with sqlite3.connect(staged / 'accounts.sqlite3') as db:
        assert db.execute("SELECT id FROM users").fetchall() == [('other-user',)]
        assert db.execute("SELECT user_id FROM deleted_account_ids").fetchall() == [('deleted-user',)]
    with sqlite3.connect(staged / 'api_jobs.sqlite3') as db:
        assert db.execute("SELECT owner_id FROM jobs").fetchall() == [('other-user',)]


def test_remote_failure_blocks_recovery_without_creating_destination(tmp_path, disaster_env):
    fake, variables, accounts, jobs = disaster_env
    old = make_snapshot(tmp_path, variables, accounts, jobs, old=True)
    new_host_registry = fresh_registry(tmp_path, 'offline-host')
    fake.reject_list = True
    with pytest.raises(remote_registry.OffsiteRegistryError, match='Unable to verify'):
        backups.stage_restore(old, tmp_path / 'must-not-exist',
                              deletion_registry=new_host_registry, verify_offsite=True)
    assert not (tmp_path / 'must-not-exist').exists()


def test_delete_marker_blocks_restore_even_when_old_version_is_readable(tmp_path, disaster_env):
    fake, variables, accounts, jobs = disaster_env
    old = make_snapshot(tmp_path, variables, accounts, jobs, old=True)
    key = remote_registry.publish_deleted_id('deleted-user')
    fake.delete_for_test(key)
    new_host_registry = fresh_registry(tmp_path, 'marked-host')
    with pytest.raises(remote_registry.OffsiteRegistryError, match='Deletion markers'):
        backups.stage_restore(old, tmp_path / 'must-not-exist',
                              deletion_registry=new_host_registry, verify_offsite=True)
    assert not (tmp_path / 'must-not-exist').exists()


def test_existing_local_record_detects_remote_total_history_loss(tmp_path, disaster_env):
    fake, variables, accounts, jobs = disaster_env
    old = make_snapshot(tmp_path, variables, accounts, jobs, old=True)
    registry = fresh_registry(tmp_path, 'surviving-local-registry')
    local_registry.record_deleted_id('deleted-user', registry=registry)
    # Model an attacker removing every remote version; there is no delete marker.
    # Surviving local history still detects the mismatch.
    with pytest.raises(remote_registry.OffsiteRegistryError, match='incomplete'):
        backups.stage_restore(old, tmp_path / 'must-not-exist',
                              deletion_registry=registry, verify_offsite=True)
    assert not (tmp_path / 'must-not-exist').exists()


def test_no_empty_history_claim_without_external_anchor(tmp_path, disaster_env):
    """Documents the non-detectable complete-loss threat; not a passing security claim.

    Both fresh local registry and an empty remote bucket are compatible with
    either a brand-new install or a maliciously erased history. Until a separate
    immutable history anchor is integrated, production must keep deletion OFF.
    """
    fake, variables, accounts, jobs = disaster_env
    old = make_snapshot(tmp_path, variables, accounts, jobs, old=True)
    new_host_registry = fresh_registry(tmp_path, 'unanchored-host')
    result = backups.stage_restore(old, tmp_path / 'unanchored-staging',
                                   deletion_registry=new_host_registry,
                                   verify_offsite=True)
    # This demonstrates a LIMITATION, not successful disaster protection.
    assert result.exists()
    assert local_registry.deleted_ids(registry=new_host_registry) == set()
