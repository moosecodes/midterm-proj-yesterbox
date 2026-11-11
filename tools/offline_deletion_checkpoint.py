"""Operator-held signed checkpoints for DigitalOcean deletion history.

Run ONLY on a trusted administrator workstation. The signing key must never be
stored on the production server. This is a detection aid, not immutability or
proof of completeness between checkpoints.

CLI uses the live Spaces version-aware verifier, which rejects markers,
overwrites, failed reads and incomplete listings. Never publish or delete
remote objects from this program.
"""
from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import stat

SCHEMA = 1
FILE_RE = re.compile(r'^anchor-(\d{6})\.json$')
SHA_RE = re.compile(r'^[0-9a-f]{64}$')
MAX_BYTES = 9_000_000


class CheckpointError(ValueError):
    pass


def _crypto():
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
    except ImportError as exc:
        raise CheckpointError('cryptography is required on the trusted Mac') from exc
    return serialization, Ed25519PrivateKey, Ed25519PublicKey


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('utf-8')


def _read_json(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise CheckpointError('Invalid checkpoint file')
    raw = path.read_bytes()
    if len(raw) > MAX_BYTES:
        raise CheckpointError('Checkpoint too large')
    def unique_pairs(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise CheckpointError('Duplicate checkpoint JSON field')
            value[key] = item
        return value
    try:
        obj = json.loads(raw, object_pairs_hook=unique_pairs)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise CheckpointError('Invalid checkpoint JSON') from exc
    return obj, raw


def _directory(path):
    path = Path(path).expanduser().absolute()
    if path.is_symlink() or not path.is_dir() or (path.stat().st_mode & 0o077):
        raise CheckpointError('Checkpoint directory must exist, be private (0700), and not be a symlink')
    return path


def _read_regular(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise CheckpointError('Invalid key file')
    return path.read_bytes()


def _write_new(path, data, mode=0o600):
    path = Path(path)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, 'O_NOFOLLOW'):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags, mode)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def generate_keys(directory, *, password):
    directory = _directory(directory)
    if len(password) < 12:
        raise CheckpointError('Use a private-key passphrase of at least 12 characters')
    serialization, Ed25519PrivateKey, _ = _crypto()
    private_path = directory / 'checkpoint-private.pem'
    public_path = directory / 'checkpoint-public.pem'
    if private_path.exists() or public_path.exists():
        raise CheckpointError('Checkpoint key already exists; never replace it')
    key = Ed25519PrivateKey.generate()
    private_bytes = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.BestAvailableEncryption(password.encode('utf-8')),
    )
    public_bytes = key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    _write_new(private_path, private_bytes)
    _write_new(public_path, public_bytes)
    return private_path, public_path


def _load_public(directory):
    serialization, _, Ed25519PublicKey = _crypto()
    obj = serialization.load_pem_public_key(_read_regular(directory / 'checkpoint-public.pem'))
    if not isinstance(obj, Ed25519PublicKey):
        raise CheckpointError('Expected an Ed25519 public key')
    return obj


def _load_private(directory, password):
    serialization, Ed25519PrivateKey, _ = _crypto()
    path = directory / 'checkpoint-private.pem'
    if path.stat().st_mode & 0o077:
        raise CheckpointError('Private key permissions must be 0600')
    try:
        key = serialization.load_pem_private_key(
            _read_regular(path), password=password.encode('utf-8'),
        )
    except (ValueError, TypeError) as exc:
        raise CheckpointError('Private key unlock failed') from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise CheckpointError('Expected an Ed25519 private key')
    if key.public_key() != _load_public(directory):
        raise CheckpointError('Signing key does not match pinned public key')
    return key


def _validate_signed(obj, public_key):
    if not isinstance(obj, dict) or set(obj) != {'payload', 'signature'}:
        raise CheckpointError('Unexpected signed checkpoint fields')
    payload = obj['payload']
    if not isinstance(payload, dict) or set(payload) != {
        'schema', 'sequence', 'previous_sha256', 'created_utc',
        'bucket', 'endpoint', 'prefix', 'digests',
    }:
        raise CheckpointError('Invalid checkpoint payload schema')
    if payload['schema'] != SCHEMA or type(payload['sequence']) is not int or payload['sequence'] < 0:
        raise CheckpointError('Invalid checkpoint schema or sequence')
    previous = payload['previous_sha256']
    if previous is not None and (not isinstance(previous, str) or not SHA_RE.fullmatch(previous)):
        raise CheckpointError('Invalid checkpoint predecessor')
    if not isinstance(payload['created_utc'], str) or not payload['created_utc'].endswith('Z'):
        raise CheckpointError('Invalid checkpoint creation time')
    try:
        datetime.fromisoformat(payload['created_utc'].replace('Z', '+00:00'))
    except ValueError as exc:
        raise CheckpointError('Invalid checkpoint timestamp') from exc
    for name in ('bucket', 'endpoint', 'prefix'):
        if not isinstance(payload[name], str) or not payload[name]:
            raise CheckpointError('Missing checkpoint scope')
    digests = payload['digests']
    if (not isinstance(digests, list) or len(digests) > 100_000
            or any(not isinstance(d, str) or not SHA_RE.fullmatch(d) for d in digests)
            or digests != sorted(set(digests))):
        raise CheckpointError('Invalid checkpoint deletion digests')
    if not isinstance(obj['signature'], str):
        raise CheckpointError('Invalid checkpoint signature')
    try:
        signature = base64.b64decode(obj['signature'], validate=True)
        public_key.verify(signature, _canonical(payload))
    except Exception as exc:
        raise CheckpointError('Checkpoint signature verification failed') from exc
    return payload


def _checkpoints(directory):
    directory = _directory(directory)
    found = {}
    for path in directory.iterdir():
        if path.is_symlink():
            raise CheckpointError('Symlink in private checkpoint directory')
        match = FILE_RE.fullmatch(path.name)
        if match:
            found[int(match.group(1))] = path
    if not found:
        return []
    expected = list(range(len(found)))
    if sorted(found) != expected:
        raise CheckpointError('Missing checkpoint sequence or invalid numbering')
    key = _load_public(directory)
    results = []
    last_sha = None
    last_set = set()
    last_scope = None
    for index in expected:
        obj, raw = _read_json(found[index])
        payload = _validate_signed(obj, key)
        if payload['sequence'] != index or payload['previous_sha256'] != last_sha:
            raise CheckpointError('Broken signed checkpoint chain')
        scope = (payload['bucket'], payload['endpoint'], payload['prefix'])
        if last_scope is not None and scope != last_scope:
            raise CheckpointError('Checkpoint storage scope changed')
        current_set = set(payload['digests'])
        if not last_set.issubset(current_set):
            raise CheckpointError('Signed checkpoint lost historical deletions')
        results.append(payload)
        last_set = current_set
        last_scope = scope
        last_sha = hashlib.sha256(raw).hexdigest()
    return results


def _remote_digests():
    # Lazy import: tests can call the pure offline verification functions.
    if __package__:
        from tools.offsite_deletion_registry import _configuration, PREFIX, remote_deleted_ids
    else:
        from offsite_deletion_registry import _configuration, PREFIX, remote_deleted_ids
    bucket, endpoint, _ = _configuration()
    digest_set = {hashlib.sha256(uid.encode('utf-8')).hexdigest() for uid in remote_deleted_ids()}
    return (bucket, endpoint, PREFIX), digest_set


def add_checkpoint(directory, *, password=None, initialize=False, remote=None):
    directory = _directory(directory)
    history = _checkpoints(directory)
    if initialize and history:
        raise CheckpointError('Genesis already exists; cannot reset history')
    if not initialize and not history:
        raise CheckpointError('Missing signed genesis checkpoint; use init only for a new empty registry')
    if remote is None:
        remote = _remote_digests()
    scope, digests = remote
    if len(scope) != 3 or not all(isinstance(s, str) and s for s in scope):
        raise CheckpointError('Invalid remote scope')
    digests = set(digests)
    if any(not isinstance(d, str) or not SHA_RE.fullmatch(d) for d in digests):
        raise CheckpointError('Invalid remote digest')
    if initialize and digests:
        raise CheckpointError('Refusing to bootstrap empty history from non-empty remote registry')
    if history:
        prior = history[-1]
        if tuple(prior[name] for name in ('bucket', 'endpoint', 'prefix')) != tuple(scope):
            raise CheckpointError('Remote scope differs from signed checkpoint')
        if not set(prior['digests']).issubset(digests):
            raise CheckpointError('Remote history is missing previously checkpointed deletions')
    else:
        prior = None
    key = _load_private(directory, password or '')
    index = len(history)
    previous = directory / f'anchor-{index - 1:06d}.json'
    payload = {
        'schema': SCHEMA,
        'sequence': index,
        'previous_sha256': hashlib.sha256(previous.read_bytes()).hexdigest() if prior else None,
        'created_utc': datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z'),
        'bucket': scope[0],
        'endpoint': scope[1],
        'prefix': scope[2],
        'digests': sorted(digests),
    }
    signed = {'payload': payload, 'signature': base64.b64encode(key.sign(_canonical(payload))).decode('ascii')}
    output = directory / f'anchor-{index:06d}.json'
    _write_new(output, _canonical(signed) + b'\n')
    return output


def verify_remote(directory, *, remote=None):
    history = _checkpoints(directory)
    if not history:
        raise CheckpointError('Signed offline checkpoint is missing')
    if remote is None:
        remote = _remote_digests()
    scope, digests = remote
    newest = history[-1]
    if tuple(scope) != tuple(newest[name] for name in ('bucket', 'endpoint', 'prefix')):
        raise CheckpointError('Remote scope does not match signed offline checkpoint')
    expected = set(newest['digests'])
    present = set(digests)
    if expected - present:
        raise CheckpointError('CRITICAL: Remote deletion history is missing offline-anchored records')
    if present - expected:
        raise CheckpointError('Remote contains newer deletions: refresh the offline checkpoint before recovery')
    return len(expected)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['keygen', 'init', 'checkpoint', 'verify'])
    parser.add_argument('--directory', required=True, type=Path,
                        help='Private checkpoint directory on trusted Mac, never production server')
    args = parser.parse_args(argv)
    try:
        if args.command == 'keygen':
            password = getpass.getpass('Choose checkpoint signing-key passphrase: ')
            repeat = getpass.getpass('Confirm passphrase: ')
            if password != repeat:
                raise CheckpointError('Passphrases do not match')
            generate_keys(args.directory, password=password)
            print('Offline checkpoint signing keys created; keep private key OFF the server')
        elif args.command in ('init', 'checkpoint'):
            password = getpass.getpass('Checkpoint signing-key passphrase: ')
            path = add_checkpoint(args.directory, password=password, initialize=args.command == 'init')
            print(f'Signed offline checkpoint created: {path.name}')
        else:
            count = verify_remote(args.directory)
            print(f'Offline checkpoint verified against complete remote history: {count} deletion IDs')
        return 0
    except (CheckpointError, OSError) as exc:
        print(f'Checkpoint operation refused: {exc}')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
