"""Offline S3 emulation; never contacts production or the internet."""
import io
import json
import sqlite3

import pytest

from tools import deletion_registry as dr
from tools import offsite_deletion_registry as offsite
from tools import backup_sqlite as backup


class FakeS3:
    """Versioned S3 mock with intentionally tiny paginated listings."""

    def __init__(self):
        self.objects = {}
        self.history = {}  # key -> [(version_id, bytes or None for delete marker)]
        self.reject_put = False
        self.reject_read = False
        self.reject_list = False
        self.return_wrong_body = False
        self.versioning = 'Enabled'

    def get_bucket_versioning(self, *, Bucket):
        return {'Status': self.versioning} if self.versioning else {}

    def put_object(self, *, Bucket, Key, Body, **kwargs):
        if self.reject_put:
            raise OSError('synthetic upload failure')
        if Key in self.history:
            raise AssertionError('No object may be overwritten by application')
        self.history[Key] = [('v1', Body)]
        self.objects[Key] = Body
        return {'ResponseMetadata': {'HTTPStatusCode': 200}, 'VersionId': 'v1'}

    def overwrite_for_test(self, key, body):
        version = 'v' + str(len(self.history[key]) + 1)
        self.history[key].append((version, body))
        self.objects[key] = body

    def delete_for_test(self, key):
        version = 'd' + str(len(self.history[key]) + 1)
        self.history[key].append((version, None))
        self.objects.pop(key, None)

    def get_object(self, *, Bucket, Key, VersionId=None):
        if self.reject_read:
            raise OSError('synthetic read failure')
        if self.return_wrong_body:
            return {'Body': io.BytesIO(b'{"broken":true}')}
        if VersionId is None:
            return {'Body': io.BytesIO(self.objects[Key])}
        for ver, body in self.history[Key]:
            if ver == VersionId:
                if body is None:
                    raise OSError('get-object cannot fetch a delete marker')
                return {'Body': io.BytesIO(body)}
        raise KeyError(VersionId)

    def list_object_versions(self, *, Bucket, Prefix, MaxKeys,
                             KeyMarker=None, VersionIdMarker=None):
        if self.reject_list:
            raise OSError('synthetic list failure')
        entries = sorted(
            ((key, ver, body) for key, versions in self.history.items()
             if key.startswith(Prefix) for ver, body in versions),
            key=lambda row: (row[0], row[1]),
        )
        if KeyMarker is None:
            start = 0
        else:
            match = next((i for i, (key, ver, _) in enumerate(entries)
                          if key == KeyMarker and ver == VersionIdMarker), None)
            if match is None:
                raise OSError('Invalid pagination marker')
            start = match + 1
        page = entries[start:start+2]
        result = {
            'Versions': [{'Key': k, 'VersionId': v}
                         for k, v, body in page if body is not None],
            'DeleteMarkers': [{'Key': k, 'VersionId': v}
                              for k, v, body in page if body is None],
            'IsTruncated': start + len(page) < len(entries),
        }
        if result['IsTruncated']:
            result['NextKeyMarker'] = page[-1][0]
            result['NextVersionIdMarker'] = page[-1][1]
        return result


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv(offsite.BUCKET_ENV, 'test-private-bucket')
    monkeypatch.setenv(offsite.ENDPOINT_ENV, 'https://nyc3.digitaloceanspaces.com')
    client = FakeS3()
    monkeypatch.setattr(offsite, '_client', lambda: client)
    registry = tmp_path / 'registry-dir' / 'registry.sqlite3'
    with dr._connect_for_write(registry):
        pass
    return client, registry


def test_put_is_append_only_and_read_back_verified(env):
    client, registry = env
    first = offsite.publish_deleted_id('opaque-user')
    second = offsite.publish_deleted_id('opaque-user')
    assert first != second
    assert len(client.objects) == 2
    assert offsite.remote_deleted_ids() == {'opaque-user'}
    assert first.startswith(offsite.PREFIX)
    assert b'email' not in client.objects[first]


def test_failure_to_upload_or_confirm_remote_record_fails_closed(env):
    client, _ = env
    client.reject_put = True
    with pytest.raises(offsite.OffsiteRegistryError, match='could not be verified'):
        offsite.publish_deleted_id('owner-a')
    client.reject_put = False
    client.return_wrong_body = True
    with pytest.raises(offsite.OffsiteRegistryError, match='could not be verified'):
        offsite.publish_deleted_id('owner-b')


def test_pagination_and_recovery_union(env):
    client, registry = env
    for i in range(5):
        offsite.publish_deleted_id(f'owner-{i}')
    dr.record_deleted_id('owner-0', registry=registry)
    assert offsite.reconcile_local_registry(registry=registry) == {f'owner-{i}' for i in range(5)}
    assert dr.deleted_ids(registry=registry) == {f'owner-{i}' for i in range(5)}


def test_missing_remote_record_never_erases_local_history(env):
    client, registry = env
    dr.record_deleted_id('deleted-owner', registry=registry)
    with pytest.raises(offsite.OffsiteRegistryError, match='incomplete'):
        offsite.reconcile_local_registry(registry=registry)
    assert dr.deleted_ids(registry=registry) == {'deleted-owner'}


def test_unavailable_or_malformed_remote_history_fails_closed(env):
    client, registry = env
    offsite.publish_deleted_id('owner-a')
    client.reject_list = True
    with pytest.raises(offsite.OffsiteRegistryError, match='Unable to verify'):
        offsite.reconcile_local_registry(registry=registry)
    client.reject_list = False
    key = next(iter(client.objects))
    client.history[key][0] = ('v1', b'not-json')
    with pytest.raises(offsite.OffsiteRegistryError, match='Invalid off-site'):
        offsite.remote_deleted_ids()


def test_remote_readback_missing_credentials_or_bad_endpoint(env, monkeypatch):
    client, registry = env
    monkeypatch.delenv(offsite.BUCKET_ENV)
    with pytest.raises(offsite.OffsiteRegistryError, match='not configured'):
        offsite.publish_deleted_id('owner-a')
    monkeypatch.setenv(offsite.BUCKET_ENV, 'test-private-bucket')
    monkeypatch.setenv(offsite.ENDPOINT_ENV, 'http://127.0.0.1:9999')
    with pytest.raises(offsite.OffsiteRegistryError, match='endpoint'):
        offsite.publish_deleted_id('owner-a')


def test_staged_restore_can_require_offsite_reconciliation(env, tmp_path):
    client, registry = env
    snapshot = tmp_path / 'snapshots' / 'bad'
    # Use same mock DB setup as the backup regression tests, but add tombstone
    # schema so the backup validator has enough account ownership metadata.
    live = tmp_path / 'live' / 'accounts.sqlite3'
    live.parent.mkdir(parents=True)
    with sqlite3.connect(live) as db:
        db.execute('CREATE TABLE users (id TEXT PRIMARY KEY, deletion_state TEXT)')
        db.execute('CREATE TABLE deleted_account_ids (user_id TEXT PRIMARY KEY, deleted_at INTEGER)')
    env_map = {
        key: str(live if name == 'accounts' else tmp_path / 'absent' / filename)
        for name, (key, filename) in backup.DATABASES.items()
    }
    snapshot = backup.create_backup(tmp_path / 'snapshots', env=env_map)
    offsite.publish_deleted_id('deleted-owner')
    with pytest.raises(ValueError, match='tombstones'):
        backup.stage_restore(snapshot, tmp_path / 'restore',
                             deletion_registry=registry, verify_offsite=True)
    assert 'deleted-owner' in dr.deleted_ids(registry=registry)
    assert not (tmp_path / 'restore').exists()


def test_remote_listing_broken_pagination_fails_closed(env):
    client, _ = env
    for i in range(4):
        offsite.publish_deleted_id(f'user-{i}')
    def broken_list(**kwargs):
        return {'Versions': [], 'DeleteMarkers': [], 'IsTruncated': True}
    client.list_object_versions = broken_list
    with pytest.raises(offsite.OffsiteRegistryError, match='Incomplete'):
        offsite.remote_deleted_ids()


def test_delete_marker_hides_current_object_but_cannot_silently_erase_history(env):
    client, registry = env
    key = offsite.publish_deleted_id('deleted-account')
    client.delete_for_test(key)
    assert key not in client.objects  # ListObjectsV2 would silently miss this.
    assert client.get_object(Bucket='x', Key=key, VersionId='v1')['Body'].read()
    with pytest.raises(offsite.OffsiteRegistryError, match='Deletion markers'):
        offsite.reconcile_local_registry(registry=registry)
    assert 'deleted-account' not in dr.deleted_ids(registry=registry)


def test_overwrite_even_with_valid_same_user_record_requires_operator_review(env):
    client, _ = env
    key = offsite.publish_deleted_id('owner-a')
    client.overwrite_for_test(key, client.objects[key])
    with pytest.raises(offsite.OffsiteRegistryError, match='Overwritten'):
        offsite.remote_deleted_ids()


def test_corrupt_old_version_cannot_be_masked_by_valid_latest_version(env):
    client, _ = env
    key = offsite.publish_deleted_id('owner-a')
    client.overwrite_for_test(key, client.objects[key])
    client.history[key][0] = ('v1', b'corrupted-old-record')
    with pytest.raises(offsite.OffsiteRegistryError, match='Invalid off-site'):
        offsite.remote_deleted_ids()


def test_delete_marker_without_remaining_version_is_not_a_clean_empty_registry(env):
    client, _ = env
    key = offsite.PREFIX + '0' * 64 + '/' + 'a' * 32
    client.history[key] = [('d1', None)]
    with pytest.raises(offsite.OffsiteRegistryError, match='Deletion markers'):
        offsite.remote_deleted_ids()


def test_suspended_versioning_fails_closed_for_publish_and_restore(env):
    client, registry = env
    client.versioning = 'Suspended'
    with pytest.raises(offsite.OffsiteRegistryError, match='write could not be verified'):
        offsite.publish_deleted_id('owner-a')
    with pytest.raises(offsite.OffsiteRegistryError, match='must be Enabled'):
        offsite.reconcile_local_registry(registry=registry)
    assert not client.objects


def test_unavailable_bucket_versioning_check_fails_closed(env):
    client, _ = env
    def unavailable(*, Bucket):
        raise OSError('storage unavailable')
    client.get_bucket_versioning = unavailable
    with pytest.raises(offsite.OffsiteRegistryError, match='Cannot verify'):
        offsite.remote_deleted_ids()


def test_repeating_version_pagination_marker_is_rejected(env):
    client, _ = env
    offsite.publish_deleted_id('owner-a')
    def stuck_listing(**kwargs):
        return {'Versions': [], 'DeleteMarkers': [], 'IsTruncated': True,
                'NextKeyMarker': 'same-key', 'NextVersionIdMarker': 'same-version'}
    client.list_object_versions = stuck_listing
    with pytest.raises(offsite.OffsiteRegistryError, match='Incomplete'):
        offsite.remote_deleted_ids()


def test_duplicate_object_version_entries_rejected(env):
    client, _ = env
    key = offsite.publish_deleted_id('owner-a')
    def duplicate_listing(**kwargs):
        return {'Versions': [{'Key': key, 'VersionId': 'v1'}] * 2,
                'IsTruncated': False}
    client.list_object_versions = duplicate_listing
    with pytest.raises(offsite.OffsiteRegistryError, match='Duplicate'):
        offsite.remote_deleted_ids()


def test_version_read_failure_does_not_reconcile(env):
    client, registry = env
    offsite.publish_deleted_id('owner-a')
    client.reject_read = True
    with pytest.raises(offsite.OffsiteRegistryError, match='Unable to verify'):
        offsite.reconcile_local_registry(registry=registry)
    assert dr.deleted_ids(registry=registry) == set()
