"""Yesterbox SQLite backup/verify/staged restore.

For a coordinated snapshot of all SQLite files, STOP API and worker first.
This tool does not back up encryption keys or OAuth client configuration.
"""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import tempfile
from datetime import datetime, timezone, timedelta

# The production backup job mounts this directory at /tools and imports
# backup_sqlite as a top-level module. The application and tests import it as
# tools.backup_sqlite. Support both layouts without altering restore checks.
if __package__:
    from tools.deletion_registry import deleted_ids, seed_from_current_accounts
else:
    from deletion_registry import deleted_ids, seed_from_current_accounts

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / '.yesterbox_cache'
DATABASES = {
    'jobs': ('YESTERBOX_JOBS_DB', 'api_jobs.sqlite3'),
    'accounts': ('YESTERBOX_ACCOUNTS_DB', 'accounts.sqlite3'),
    'worker_state': ('YESTERBOX_WORKER_STATE_DB', 'worker_state.sqlite3'),
    'usage': ('YESTERBOX_USAGE_DB', 'openai_usage.sqlite3'),
    'draft_ledger': ('YESTERBOX_DRAFT_LEDGER_DB', 'draft_ledger.sqlite3'),
    'sessions': ('YESTERBOX_SESSIONS_DB', 'sessions.sqlite3'),
    'oauth_state': ('YESTERBOX_OAUTH_STATE_DB', 'oauth_states.sqlite3'),
    'security': ('YESTERBOX_SECURITY_DB', 'security.sqlite3'),
}
SNAPSHOT_PREFIX = 'yesterbox-backup-'
SCHEMA_VERSION = 1


def _private_dir(path):
    path = Path(path)
    if path.is_symlink():
        raise ValueError('Refusing symlink directory')
    if not path.exists():
        path.mkdir(mode=0o700, parents=True)
    if not path.is_dir():
        raise ValueError('Expected directory')
    if os.name == 'posix':
        path.chmod(0o700)
    return path


def _regular_file(path):
    path = Path(path)
    mode = path.lstat().st_mode
    if not stat.S_ISREG(mode) or stat.S_ISLNK(mode):
        raise ValueError('Refusing non-regular database or backup file')


def _hash(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def _verify_sqlite(path):
    # Immutable read-only view prevents verification from modifying source files.
    connection = sqlite3.connect(f'{Path(path).resolve().as_uri()}?mode=ro&immutable=1', uri=True)
    try:
        row = connection.execute('PRAGMA integrity_check').fetchone()
        if row is None or row[0] != 'ok':
            raise ValueError('SQLite integrity check failed')
    finally:
        connection.close()


def _paths(env):
    return {key: Path(env.get(var, str(CACHE / default))) for key, (var, default) in DATABASES.items()}


def create_backup(backup_root, *, env=None, require_all=False, keep=None, max_age_days=None, now=None):
    env = os.environ if env is None else env
    if keep is not None and keep < 1:
        raise ValueError('Retention count must be at least one')
    if max_age_days is not None and max_age_days < 1:
        raise ValueError('Retention age must be at least one day')
    backup_root = _private_dir(backup_root)
    sources = _paths(env)
    if backup_root.resolve() == CACHE.resolve() or backup_root.resolve().is_relative_to(CACHE.resolve()):
        raise ValueError('Store backups outside the live cache directory')
    present = {}
    for name, source in sources.items():
        if source.is_symlink():
            raise ValueError('Refusing symlink database')
        if source.exists():
            _regular_file(source)
            present[name] = source
        elif require_all:
            raise FileNotFoundError(f'Missing required database: {name}')
    if not present:
        raise ValueError('No existing SQLite databases found; refusing empty backup')
    instant = now or datetime.now(timezone.utc)
    stamp = instant.strftime('%Y%m%dT%H%M%S%fZ')
    target = backup_root / (SNAPSHOT_PREFIX + stamp)
    if target.exists() or target.is_symlink():
        raise FileExistsError('Backup snapshot already exists')
    staging = Path(tempfile.mkdtemp(prefix='.yesterbox-incomplete-', dir=backup_root))
    staging.chmod(0o700)
    try:
        entries = {}
        for name, source in present.items():
            dest = staging / DATABASES[name][1]
            # source opened read-only; SQLite online backup includes committed WAL state.
            uri = source.resolve().as_uri() + '?mode=ro'
            with sqlite3.connect(uri, uri=True, timeout=30) as live:
                with sqlite3.connect(dest) as copy:
                    live.backup(copy, pages=100, sleep=0.1)
            dest.chmod(0o600)
            _verify_sqlite(dest)
            entries[name] = {'file': dest.name, 'sha256': _hash(dest), 'bytes': dest.stat().st_size}
        manifest = {'version': SCHEMA_VERSION, 'created_utc': instant.isoformat(), 'databases': entries,
                    'coordinated_shutdown_required': True}
        manifest_path = staging / 'manifest.json'
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + '\n')
        manifest_path.chmod(0o600)
        staging.rename(target)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    # Prune only after a verified new backup; never touch unrecognized paths.
    # Keep the newest `keep` local snapshots; when age is also given, retain
    # recent snapshots even if more than `keep`. Always preserve the newest.
    if keep is not None or max_age_days is not None:
        candidates = sorted((x for x in backup_root.iterdir()
                             if x.is_dir() and not x.is_symlink() and
                             re.fullmatch(r'yesterbox-backup-\d{8}T\d{12}Z', x.name)), reverse=True)
        min_keep = keep if keep is not None else 1
        cutoff = instant - timedelta(days=max_age_days) if max_age_days is not None else None
        for i, old in enumerate(candidates):
            if i < min_keep:
                continue
            if cutoff is not None:
                try:
                    stamp = datetime.strptime(old.name[len(SNAPSHOT_PREFIX):], '%Y%m%dT%H%M%S%fZ').replace(tzinfo=timezone.utc)
                except ValueError:
                    continue
                if stamp >= cutoff:
                    continue
            verify_backup(old)  # Never delete unknown or corrupt backup automatically.
            shutil.rmtree(old)
    return target


def verify_backup(snapshot):
    snapshot = Path(snapshot)
    if snapshot.is_symlink() or not snapshot.is_dir():
        raise ValueError('Invalid snapshot directory')
    manifest_file = snapshot / 'manifest.json'
    _regular_file(manifest_file)
    manifest = json.loads(manifest_file.read_text())
    if manifest.get('version') != SCHEMA_VERSION or not isinstance(manifest.get('databases'), dict):
        raise ValueError('Invalid snapshot manifest')
    entries = manifest['databases']
    if not entries or set(entries) - set(DATABASES):
        raise ValueError('Unknown or empty database entries')
    for name, info in entries.items():
        if not isinstance(info, dict) or info.get('file') != DATABASES[name][1]:
            raise ValueError('Unexpected backup file name')
        path = snapshot / info['file']
        _regular_file(path)
        if path.stat().st_size != info['bytes'] or _hash(path) != info['sha256']:
            raise ValueError('Backup checksum mismatch')
        _verify_sqlite(path)
    return manifest


# Fixed ownership map: do not infer ownership in legacy/unowned tables.
OWNER_TABLES = {
    'accounts': (('users', 'id'), ('google_credentials', 'user_id')),
    'jobs': (('jobs', 'owner_id'),),
    'draft_ledger': (
        ('draft_approvals', 'user_id'), ('draft_message_approvals', 'user_id'),
        ('local_reply_previews', 'user_id'),
    ),
    'sessions': (('browser_sessions', 'user_id'),),
    'usage': (('openai_usage', 'owner_id'), ('ai_budget_reservations', 'owner_id')),
}


def _assert_deletion_safe(db_dir, manifest, registry_path):
    """Refuse staging old snapshots that would resurrect deleted users/data.

    Registry is independent of the snapshot and must be retained across
    disaster recovery. Never silently replace it with an empty registry.
    """
    ids = deleted_ids(registry=registry_path)  # Required, even when empty.
    entries = manifest['databases']
    if ids and 'accounts' not in entries:
        raise ValueError('Restore lacks accounts database needed to preserve deletion tombstones')
    if not ids:
        return
    for name, tables in OWNER_TABLES.items():
        if name not in entries:
            continue
        source = Path(db_dir) / entries[name]['file']
        with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as db:
            db.execute('PRAGMA query_only=ON')
            present = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if name == 'accounts':
                if 'deleted_account_ids' not in present:
                    raise ValueError('Restore lacks persistent deletion tombstones')
                recorded = {row[0] for row in db.execute('SELECT user_id FROM deleted_account_ids')}
                if not ids.issubset(recorded):
                    raise ValueError('Restore would lose newer account deletion tombstones')
            for table, owner_col in tables:
                if table not in present:
                    continue
                # Fail closed on schema drift; never assume an unknown owner field.
                columns = {row[1] for row in db.execute(f'PRAGMA table_info({table})')}
                if owner_col not in columns:
                    raise ValueError('Unexpected account ownership schema in restore')
                for user_id in ids:
                    if db.execute(f'SELECT 1 FROM {table} WHERE {owner_col}=? LIMIT 1',
                                  (user_id,)).fetchone():
                        raise ValueError('Restore would resurrect deleted account data')


def stage_restore(snapshot, dest, *, deletion_registry, verify_offsite=False, offline_checkpoint_dir=None):
    # Restore always stages into a new directory; never overwrites production files.
    # Production staging requires an independently held signed checkpoint.
    # Never infer 'no deletions' from an empty remote bucket after server loss.
    production = os.environ.get('YESTERBOX_ENV') == 'production'
    if production and offline_checkpoint_dir is None:
        raise ValueError('Production restore requires independently held signed deletion checkpoints')
    if verify_offsite or production or offline_checkpoint_dir is not None:
        if __package__:
            from tools.offsite_deletion_registry import reconcile_local_registry
        else:
            from offsite_deletion_registry import reconcile_local_registry
        # Populate the local registry first. If remote history later changes,
        # the local records still protect staging from resurrecting deleted IDs.
        reconcile_local_registry(registry=deletion_registry)
        if offline_checkpoint_dir is not None:
            if __package__:
                from tools.offline_deletion_checkpoint import verify_remote
            else:
                from offline_deletion_checkpoint import verify_remote
            verify_remote(offline_checkpoint_dir)
    manifest = verify_backup(snapshot)
    _assert_deletion_safe(Path(snapshot), manifest, deletion_registry)
    dest = Path(dest)
    if dest.exists() or dest.is_symlink():
        raise FileExistsError('Restore destination must not exist')
    if dest.resolve().is_relative_to(CACHE.resolve()):
        raise ValueError('Refusing restore into live SQLite directory')
    _private_dir(dest.parent)
    staging = Path(tempfile.mkdtemp(prefix='.restore-incomplete-', dir=dest.parent))
    staging.chmod(0o700)
    try:
        for info in manifest['databases'].values():
            source = Path(snapshot) / info['file']
            target = staging / info['file']
            shutil.copyfile(source, target, follow_symlinks=False)
            target.chmod(0o600)
            _verify_sqlite(target)
            if _hash(target) != info['sha256']:
                raise ValueError('Staged restore checksum mismatch')
        _assert_deletion_safe(staging, manifest, deletion_registry)
        shutil.copyfile(Path(snapshot) / 'manifest.json', staging / 'manifest.json')
        (staging / 'manifest.json').chmod(0o600)
        staging.rename(dest)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return dest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    backup = sub.add_parser('backup', help='Back up currently configured SQLite databases')
    backup.add_argument('--dest', required=True, type=Path, help='Root folder OUTSIDE live SQLite storage')
    backup.add_argument('--require-all', action='store_true', help='Fail if any of eight databases are missing')
    backup.add_argument('--keep', type=int, help='Keep newest N verified local snapshots (optional)')
    backup.add_argument('--max-age-days', type=int, help='Prune verified local snapshots older than N days, retaining newest')
    verify = sub.add_parser('verify', help='Verify checksum and integrity of all snapshot databases')
    verify.add_argument('snapshot', type=Path)
    restore = sub.add_parser('restore-staging', help='Extract into new directory, never into live data')
    restore.add_argument('snapshot', type=Path)
    restore.add_argument('--dest', required=True, type=Path)
    restore.add_argument('--deletion-registry', required=True, type=Path, help='Independent persistent registry, NOT from the old backup')
    restore.add_argument('--verify-offsite', action='store_true', help='Require complete live Spaces registry reconciliation before staging')
    restore.add_argument('--offline-checkpoint-dir', type=Path, help='Operator-held signed checkpoints and public key; mandatory for production staging')
    seed = sub.add_parser('seed-deletion-registry', help='Initialize registry from TRUSTED current live accounts DB')
    seed.add_argument('--current-accounts-db', type=Path, required=True)
    seed.add_argument('--deletion-registry', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == 'backup':
            path = create_backup(args.dest, require_all=args.require_all, keep=args.keep, max_age_days=args.max_age_days)
            print(f'Backup verified: {path}')
        elif args.command == 'verify':
            manifest = verify_backup(args.snapshot)
            print(f"Verified {len(manifest['databases'])} SQLite databases")
        elif args.command == 'restore-staging':
            path = stage_restore(args.snapshot, args.dest, deletion_registry=args.deletion_registry, verify_offsite=args.verify_offsite, offline_checkpoint_dir=args.offline_checkpoint_dir)
            print(f'Staged restore verified: {path}')
        else:
            count = seed_from_current_accounts(args.current_accounts_db, registry=args.deletion_registry)
            print(f'Deletion registry synchronized from trusted accounts DB: {count} IDs')
    except (OSError, ValueError, sqlite3.Error, KeyError, TypeError) as exc:
        print(f'Backup operation failed: {type(exc).__name__}: {exc}')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
