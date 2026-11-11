"""Synthetic, entirely offline signed checkpoint tests; never call Spaces."""
import hashlib
import json
from pathlib import Path

import pytest
from tools import offline_deletion_checkpoint as cp


@pytest.fixture
def env(tmp_path):
    directory = tmp_path / 'offserver'
    directory.mkdir(mode=0o700)
    password = 'correct horse battery staple'
    cp.generate_keys(directory, password=password)
    scope = ('yesterbox-deletion-registry', 'https://nyc3.digitaloceanspaces.com', 'deletion-registry/v1/')
    def remote(*ids):
        return scope, {hashlib.sha256(x.encode()).hexdigest() for x in ids}
    return directory, password, remote


def test_signed_genesis_and_restore_verification(env):
    directory, password, remote = env
    cp.add_checkpoint(directory, password=password, initialize=True, remote=remote())
    assert cp.verify_remote(directory, remote=remote()) == 0
    second = cp.add_checkpoint(directory, password=password, remote=remote('deleted-user'))
    assert second.name == 'anchor-000001.json'
    assert cp.verify_remote(directory, remote=remote('deleted-user')) == 1
    assert second.stat().st_mode & 0o077 == 0


def test_remote_total_erasure_detected_even_after_server_loss(env):
    directory, password, remote = env
    cp.add_checkpoint(directory, password=password, initialize=True, remote=remote())
    cp.add_checkpoint(directory, password=password, remote=remote('alice'))
    with pytest.raises(cp.CheckpointError, match='CRITICAL'):
        cp.verify_remote(directory, remote=remote())


def test_new_deletion_since_last_checkpoint_blocks_restoration(env):
    directory, password, remote = env
    cp.add_checkpoint(directory, password=password, initialize=True, remote=remote())
    with pytest.raises(cp.CheckpointError, match='newer deletions'):
        cp.verify_remote(directory, remote=remote('new-user'))


def test_initialize_fails_if_remote_nonempty(env):
    directory, password, remote = env
    with pytest.raises(cp.CheckpointError, match='non-empty'):
        cp.add_checkpoint(directory, password=password, initialize=True, remote=remote('alice'))
    assert not list(directory.glob('anchor-*.json'))


def test_checkpoint_refuses_remote_rollback(env):
    directory, password, remote = env
    cp.add_checkpoint(directory, password=password, initialize=True, remote=remote())
    cp.add_checkpoint(directory, password=password, remote=remote('alice'))
    with pytest.raises(cp.CheckpointError, match='missing previously'):
        cp.add_checkpoint(directory, password=password, remote=remote())


def test_signature_tampering_fails_closed(env):
    directory, password, remote = env
    file = cp.add_checkpoint(directory, password=password, initialize=True, remote=remote())
    obj = json.loads(file.read_text())
    obj['payload']['created_utc'] = '2026-11-10T11:22:33Z'
    file.write_text(json.dumps(obj))
    with pytest.raises(cp.CheckpointError, match='signature'):
        cp.verify_remote(directory, remote=remote())


def test_removed_checkpoint_breaks_chain(env):
    directory, password, remote = env
    cp.add_checkpoint(directory, password=password, initialize=True, remote=remote())
    cp.add_checkpoint(directory, password=password, remote=remote('alice'))
    cp.add_checkpoint(directory, password=password, remote=remote('alice', 'bob'))
    (directory / 'anchor-000001.json').unlink()
    with pytest.raises(cp.CheckpointError, match='Missing checkpoint sequence'):
        cp.verify_remote(directory, remote=remote('alice', 'bob'))


def test_replaced_key_fails_closed(env):
    directory, password, remote = env
    cp.add_checkpoint(directory, password=password, initialize=True, remote=remote())
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    new_public = Ed25519PrivateKey.generate().public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    (directory / 'checkpoint-public.pem').write_bytes(new_public)
    with pytest.raises(cp.CheckpointError, match='signature'):
        cp.verify_remote(directory, remote=remote())


def test_wrong_key_password_fails_without_creating_checkpoint(env):
    directory, password, remote = env
    with pytest.raises(cp.CheckpointError, match='unlock'):
        cp.add_checkpoint(directory, password='incorrect passphrase', initialize=True, remote=remote())
    assert not list(directory.glob('anchor-*.json'))


def test_private_directory_and_symlink_safety(env, tmp_path):
    directory, password, remote = env
    directory.chmod(0o755)
    with pytest.raises(cp.CheckpointError, match='private'):
        cp.add_checkpoint(directory, password=password, initialize=True, remote=remote())
    directory.chmod(0o700)
    link = tmp_path / 'link'
    link.symlink_to(directory, target_is_directory=True)
    with pytest.raises(cp.CheckpointError, match='private'):
        cp.add_checkpoint(link, password=password, initialize=True, remote=remote())


def test_genesis_never_reset_and_output_never_overwritten(env):
    directory, password, remote = env
    cp.add_checkpoint(directory, password=password, initialize=True, remote=remote())
    with pytest.raises(cp.CheckpointError, match='Genesis already exists'):
        cp.add_checkpoint(directory, password=password, initialize=True, remote=remote())
    cp.add_checkpoint(directory, password=password, remote=remote('alice'))
    assert len(list(directory.glob('anchor-*.json'))) == 2


def test_production_restore_refuses_without_offline_anchor(tmp_path, monkeypatch):
    from tools import backup_sqlite as backups
    monkeypatch.setenv('YESTERBOX_ENV', 'production')
    with pytest.raises(ValueError, match='independently held signed deletion checkpoints'):
        backups.stage_restore(tmp_path / 'anything', tmp_path / 'dest',
                              deletion_registry=tmp_path / 'local' / 'registry.sqlite3')
    assert not (tmp_path / 'dest').exists()


def test_production_restore_refuses_missing_remote_record_covered_by_offline_anchor(
        tmp_path, monkeypatch, env):
    from tools import backup_sqlite as backups
    from tools import deletion_registry as local
    from tools import offsite_deletion_registry as remote_mod

    directory, password, remote = env
    cp.add_checkpoint(directory, password=password, initialize=True, remote=remote())
    cp.add_checkpoint(directory, password=password, remote=remote('deleted-user'))
    monkeypatch.setenv('YESTERBOX_ENV', 'production')
    local_path = tmp_path / 'local' / 'registry.sqlite3'
    with local._connect_for_write(local_path):
        pass
    # A hypothetical attacker erased every remote object version. The local
    # registry was also lost and reconstructed empty on the replacement host.
    monkeypatch.setattr(remote_mod, 'remote_deleted_ids', lambda **kwargs: set())
    monkeypatch.setattr(cp, '_remote_digests', lambda: remote())
    with pytest.raises(cp.CheckpointError, match='CRITICAL'):
        backups.stage_restore(tmp_path / 'snapshot', tmp_path / 'restored',
                              deletion_registry=local_path,
                              offline_checkpoint_dir=directory)
    assert not (tmp_path / 'restored').exists()
