"""Two-person, offline-signed approval for pending account deletion.

The operator signs from an independent workstation; production only has a
pinned Ed25519 public key and a read/write versioned Spaces registry. Never
place checkpoint-private.pem on production. The signed receipt and checkpoint
are intentionally small, non-secret authorization documents containing only
random internal IDs (treat as private operational metadata nonetheless).
"""
from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time

from tools import offline_deletion_checkpoint as cp
from tools import offsite_deletion_registry as remote_registry

PUBLIC_KEY_ENV = 'YESTERBOX_DELETION_SIGNER_PUBLIC_KEY'
PUBLIC_SHA_ENV = 'YESTERBOX_DELETION_SIGNER_PUBLIC_SHA256'
PURPOSE = 'yesterbox-account-deletion-finalize-v1'
MAX_APPROVAL_AGE_SECONDS = 900
NONCE_RE = re.compile(r'^[0-9a-f]{64}$')


class ApprovalError(RuntimeError):
    """Approval unavailable, stale, forged, or inconsistent: never clean up."""


def _utc_seconds(value):
    if type(value) is not int or value < 0:
        raise ApprovalError('Invalid approval timestamp')
    return value


def _load_document(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > cp.MAX_BYTES:
        raise ApprovalError('Invalid approval document')
    try:
        obj, _ = cp._read_json(path)
    except (cp.CheckpointError, OSError, TypeError) as exc:
        raise ApprovalError('Approval document is unreadable') from exc
    if not isinstance(obj, dict):
        raise ApprovalError('Invalid approval document schema')
    return obj


def validate_request(request):
    if not isinstance(request, dict) or set(request) != {'schema', 'purpose', 'user_id', 'nonce', 'requested_at'}:
        raise ApprovalError('Invalid pending request')
    if (type(request['schema']) is not int or request['schema'] != 1
            or request['purpose'] != PURPOSE or not isinstance(request['user_id'], str)
            or not request['user_id'] or len(request['user_id']) > 128
            or any(ord(ch) < 32 for ch in request['user_id'])
            or not isinstance(request['nonce'], str)
            or not NONCE_RE.fullmatch(request['nonce'])):
        raise ApprovalError('Invalid pending request')
    _utc_seconds(request['requested_at'])
    return request


def make_request(*, user_id, nonce, requested_at):
    return validate_request({'schema': 1, 'purpose': PURPOSE,
                             'user_id': user_id, 'nonce': nonce,
                             'requested_at': requested_at})


def issue_approval(directory, request, *, password, remote=None, now=None):
    """Run ONLY on Mac, after remote deletion history has been checkpointed.

    Does not upload or mutate Spaces objects. Expects the complete signed chain
    on a trusted workstation; refuses to sign until it matches Spaces exactly.
    """
    request = validate_request(request)
    directory = cp._directory(directory)
    history = cp._checkpoints(directory)
    if len(history) < 2:
        raise ApprovalError('A post-request signed checkpoint is required')
    if remote is None:
        cp.verify_remote(directory)
    else:
        cp.verify_remote(directory, remote=remote)
    anchor_file = directory / f'anchor-{len(history) - 1:06d}.json'
    anchor, raw = cp._read_json(anchor_file)
    uid_digest = hashlib.sha256(request['user_id'].encode('utf-8')).hexdigest()
    if uid_digest not in history[-1]['digests']:
        raise ApprovalError('Pending account is absent from the latest checkpoint')
    now = int(time.time()) if now is None else int(now)
    if request['requested_at'] > now + 60:
        raise ApprovalError('Pending request timestamp is in the future')
    key = cp._load_private(directory, password)
    approval_payload = {
        'schema': 1, 'purpose': PURPOSE, 'user_id': request['user_id'],
        'nonce': request['nonce'], 'requested_at': request['requested_at'],
        'checkpoint_sha256': hashlib.sha256(raw).hexdigest(),
        'issued_at': now, 'expires_at': now + MAX_APPROVAL_AGE_SECONDS,
    }
    signature = base64.b64encode(key.sign(cp._canonical(approval_payload))).decode('ascii')
    return {'payload': approval_payload, 'signature': signature, 'checkpoint': anchor}


def _pinned_public_key():
    filename = os.environ.get(PUBLIC_KEY_ENV, '')
    expected_hash = os.environ.get(PUBLIC_SHA_ENV, '')
    if not filename or not re.fullmatch(r'[0-9a-f]{64}', expected_hash):
        raise ApprovalError('Pinned deletion-approval public key is not configured')
    path = Path(filename)
    if path.is_symlink() or not path.is_file():
        raise ApprovalError('Pinned deletion-approval public key is unavailable')
    raw = path.read_bytes()
    if len(raw) > 8192 or hashlib.sha256(raw).hexdigest() != expected_hash:
        raise ApprovalError('Pinned deletion-approval public key fingerprint mismatch')
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        public = serialization.load_pem_public_key(raw)
        if not isinstance(public, Ed25519PublicKey):
            raise ApprovalError('Expected Ed25519 public key')
        return public
    except (TypeError, ValueError) as exc:
        raise ApprovalError('Invalid pinned approval public key') from exc


def require_pinned_signer():
    """Check readiness before accepting a deletion request."""
    return _pinned_public_key()


def verify_approval(approval, *, request, now=None, remote=None):
    """Verify pinned signatures, correct nonce, short TTL and full remote set.

    The provided checkpoint is independently signed by the pinned Mac key.
    The entire remote history (including historical versions) must exactly
    match the checkpoint, so an older anchor cannot authorize a new deletion.
    """
    request = validate_request(request)
    if not isinstance(approval, dict) or set(approval) != {'payload', 'signature', 'checkpoint'}:
        raise ApprovalError('Unexpected approval fields')
    p = approval['payload']
    expected_fields = {'schema', 'purpose', 'user_id', 'nonce', 'requested_at',
                       'checkpoint_sha256', 'issued_at', 'expires_at'}
    if not isinstance(p, dict) or set(p) != expected_fields:
        raise ApprovalError('Invalid approval payload')
    if (p['schema'] != 1 or type(p['schema']) is not int or p['purpose'] != PURPOSE
            or any(p.get(f) != request[f] for f in ('user_id', 'nonce', 'requested_at'))
            or not isinstance(p['checkpoint_sha256'], str)
            or not cp.SHA_RE.fullmatch(p['checkpoint_sha256'])):
        raise ApprovalError('Approval does not match pending deletion')
    issued, expiry = _utc_seconds(p['issued_at']), _utc_seconds(p['expires_at'])
    now = int(time.time()) if now is None else int(now)
    if (issued > now + 60 or issued < request['requested_at']
            or expiry <= now or expiry != issued + MAX_APPROVAL_AGE_SECONDS):
        raise ApprovalError('Deletion approval is expired or temporally invalid')
    public = _pinned_public_key()
    try:
        sig = base64.b64decode(approval['signature'], validate=True)
        public.verify(sig, cp._canonical(p))
    except Exception as exc:
        raise ApprovalError('Deletion approval signature invalid') from exc
    anchor = approval['checkpoint']
    try:
        anchor_payload = cp._validate_signed(anchor, public)
    except (cp.CheckpointError, TypeError, ValueError) as exc:
        raise ApprovalError('Signed checkpoint validation failed') from exc
    if (hashlib.sha256(cp._canonical(anchor) + b'\n').hexdigest()
            != p['checkpoint_sha256']):
        raise ApprovalError('Approval binds a different checkpoint')
    if (anchor_payload['sequence'] < 1 or not anchor_payload['previous_sha256']
            or hashlib.sha256(p['user_id'].encode('utf-8')).hexdigest()
            not in anchor_payload['digests']):
        raise ApprovalError('Checkpoint does not independently anchor this deletion')
    if remote is None:
        from tools.offsite_deletion_registry import remote_deleted_ids
        ids = remote_deleted_ids()
        bucket, endpoint, _ = remote_registry._configuration()
        scope = (bucket, endpoint, remote_registry.PREFIX)
        digests = {hashlib.sha256(uid.encode('utf-8')).hexdigest() for uid in ids}
    else:
        scope, digests = remote
    if tuple(scope) != tuple(anchor_payload[name] for name in ('bucket', 'endpoint', 'prefix')):
        raise ApprovalError('Deletion checkpoint storage scope mismatch')
    if set(digests) != set(anchor_payload['digests']):
        raise ApprovalError('Deletion history differs from signed checkpoint')
    return hashlib.sha256(cp._canonical(approval)).hexdigest()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    request_cmd = commands.add_parser('request', help='Export server-side pending request; no personal email content')
    request_cmd.add_argument('--user-id', required=True)
    request_cmd.add_argument('--output', type=Path, required=True)
    approve_cmd = commands.add_parser('approve', help='Sign approval on trusted Mac; requires read-only Spaces access')
    approve_cmd.add_argument('--directory', type=Path, required=True)
    approve_cmd.add_argument('--request', type=Path, required=True)
    approve_cmd.add_argument('--output', type=Path, required=True)
    finalize_cmd = commands.add_parser('finalize', help='Operator-only destructive cleanup on server')
    finalize_cmd.add_argument('--receipt', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == 'request':
            from api.account_delete import pending_request
            request = pending_request(args.user_id)
            cp._write_new(args.output, cp._canonical(request) + b'\n')
            print('Pending deletion request exported to:', args.output)
        elif args.command == 'approve':
            import getpass
            password = getpass.getpass('Offline signing-key passphrase: ')
            signed = issue_approval(args.directory, _load_document(args.request), password=password)
            cp._write_new(args.output, cp._canonical(signed) + b'\n')
            print('Signed one-time approval created:', args.output)
        else:
            from api.account_delete import finalize_account
            result = finalize_account(_load_document(args.receipt))
            print('Account deletion finished:', result['deleted'])
        return 0
    except (ApprovalError, cp.CheckpointError, OSError, ValueError, RuntimeError) as exc:
        print('Deletion approval refused:', type(exc).__name__)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
