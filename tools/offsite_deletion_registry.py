"""Fail-closed, append-only off-site account-deletion registry.

Each deleted internal account ID is recorded under a unique object key in a
PRIVATE, long-retained Spaces bucket. No email, Google subject or OAuth tokens.
Objects MUST NOT be covered by ordinary 30-day database backup retention.

The off-site store is an independently administered recovery authority. A
successful PUT is not enough: the exact new object must also be read back.
At restore time the complete off-site set is reconciled with the local registry
BEFORE any backed-up database is staged.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from urllib.parse import urlparse

# The backup utility also imports tools/ directly in a minimal container.
if __package__:
    from tools.deletion_registry import _write_transaction, deleted_ids
else:
    from deletion_registry import _write_transaction, deleted_ids

PREFIX = 'deletion-registry/v1/'
BUCKET_ENV = 'YESTERBOX_OFFSITE_DELETION_BUCKET'
ENDPOINT_ENV = 'YESTERBOX_OFFSITE_DELETION_ENDPOINT'
REGION_ENV = 'YESTERBOX_OFFSITE_DELETION_REGION'
MAX_ENTRIES = 100_000
MAX_OBJECT_BYTES = 2048


class OffsiteRegistryError(RuntimeError):
    """Missing/inconsistent remote authority; never proceed with deletion."""


def _configuration():
    bucket = os.environ.get(BUCKET_ENV, '').strip()
    endpoint = os.environ.get(ENDPOINT_ENV, '').strip()
    if not bucket or not endpoint:
        raise OffsiteRegistryError('Independent off-site deletion registry is not configured')
    parsed = urlparse(endpoint)
    if parsed.scheme != 'https' or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ('', '/'):
        raise OffsiteRegistryError('Invalid off-site registry endpoint')
    if not parsed.hostname or not parsed.hostname.endswith('.digitaloceanspaces.com'):
        raise OffsiteRegistryError('Off-site registry endpoint must be DigitalOcean Spaces HTTPS')
    return bucket, endpoint, os.environ.get(REGION_ENV, 'nyc3')


def _client():
    bucket, endpoint, region = _configuration()
    # Lazy import: other paths in the backup utility run in a minimal Python image.
    import boto3
    from botocore.config import Config
    return boto3.client(
        's3', endpoint_url=endpoint, region_name=region,
        config=Config(signature_version='s3v4',
                      s3={'addressing_style': 'virtual'},
                      connect_timeout=5, read_timeout=10,
                      retries={'max_attempts': 2, 'mode': 'standard'}),
    )


def _validate_id(user_id):
    if not isinstance(user_id, str) or not user_id or len(user_id) > 128:
        raise OffsiteRegistryError('Invalid internal account identifier')
    if any(ord(c) < 32 for c in user_id):
        raise OffsiteRegistryError('Invalid internal account identifier')
    return user_id


def _digest(user_id):
    return hashlib.sha256(user_id.encode('utf-8')).hexdigest()


def _record_bytes(user_id, recorded_at):
    return json.dumps({'schema': 1, 'user_id': user_id,
                       'digest': _digest(user_id), 'recorded_at': recorded_at},
                      sort_keys=True, separators=(',', ':')).encode('utf-8')


def _verify_record(key, data):
    if not isinstance(data, (bytes, bytearray)) or len(data) > MAX_OBJECT_BYTES:
        raise OffsiteRegistryError('Unexpected off-site record size')
    try:
        payload = json.loads(data)
        uid = _validate_id(payload['user_id'])
        recorded_at = payload['recorded_at']
        if set(payload) != {'schema', 'user_id', 'digest', 'recorded_at'} or payload['schema'] != 1:
            raise ValueError('schema')
        if type(recorded_at) is not int or recorded_at < 0:
            raise ValueError('timestamp')
        if payload['digest'] != _digest(uid):
            raise ValueError('digest')
        key_prefix = PREFIX + _digest(uid) + '/'
        suffix = key[len(key_prefix):]
        if not key.startswith(key_prefix) or len(suffix) != 32 or any(ch not in '0123456789abcdef' for ch in suffix):
            raise ValueError('key')
        return uid
    except (KeyError, TypeError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OffsiteRegistryError('Invalid off-site deletion record') from exc


def _read_object(client, bucket, key):
    result = client.get_object(Bucket=bucket, Key=key)
    body = result['Body']
    try:
        content = body.read(MAX_OBJECT_BYTES + 1)
    finally:
        body.close()
    return _verify_record(key, content)


def publish_deleted_id(user_id, *, client=None):
    """Append and confirm remote durability. Never overwrite a prior marker."""
    uid = _validate_id(user_id)
    bucket, _, _ = _configuration()
    if client is None:
        client = _client()
    key = PREFIX + _digest(uid) + '/' + uuid.uuid4().hex
    data = _record_bytes(uid, int(time.time()))
    try:
        client.put_object(Bucket=bucket, Key=key, Body=data,
                          ContentType='application/json', CacheControl='no-store')
        verified_id = _read_object(client, bucket, key)
    except Exception as exc:
        raise OffsiteRegistryError('Off-site deletion write could not be verified') from exc
    if verified_id != uid:
        raise OffsiteRegistryError('Off-site deletion record read-back mismatch')
    return key


def remote_deleted_ids(*, client=None):
    """Fetch every remote record; errors and incomplete listings fail closed."""
    bucket, _, _ = _configuration()
    if client is None:
        client = _client()
    ids = set()
    continuation = None
    seen_tokens = set()
    n = 0
    try:
        while True:
            kwargs = {'Bucket': bucket, 'Prefix': PREFIX, 'MaxKeys': 1000}
            if continuation:
                kwargs['ContinuationToken'] = continuation
            response = client.list_objects_v2(**kwargs)
            for item in response.get('Contents', []):
                key = item['Key']
                if not key.startswith(PREFIX) or key.endswith('/'):
                    raise OffsiteRegistryError('Invalid object inside deletion registry prefix')
                n += 1
                if n > MAX_ENTRIES:
                    raise OffsiteRegistryError('Deletion registry object count exceeds safety limit')
                ids.add(_read_object(client, bucket, key))
            if not response.get('IsTruncated', False):
                return ids
            continuation = response.get('NextContinuationToken')
            if not continuation or continuation in seen_tokens:
                raise OffsiteRegistryError('Incomplete off-site deletion registry listing')
            seen_tokens.add(continuation)
    except OffsiteRegistryError:
        raise
    except Exception as exc:
        raise OffsiteRegistryError('Unable to verify complete off-site deletion registry') from exc


def reconcile_local_registry(*, registry=None, client=None):
    """Rebuild local registry from remote authority; detect remote rollback/loss.

    Local records are never discarded. A local ID absent from remote is an
    operator incident and must not be automatically re-published during restore.
    """
    remote = remote_deleted_ids(client=client)
    local = deleted_ids(registry=registry)  # Existing local state is required.
    if local - remote:
        raise OffsiteRegistryError('Off-site deletion history is incomplete')
    if remote - local:
        with _write_transaction(registry=registry) as db:
            db.executemany(
                'INSERT OR IGNORE INTO deleted_users (user_id,recorded_at) VALUES (?,?)',
                ((uid, int(time.time())) for uid in sorted(remote - local)),
            )
    return remote
