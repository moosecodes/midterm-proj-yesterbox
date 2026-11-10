# Yesterbox account-deletion recovery guard (Fix 3E, stage 1)

## Status

Development-only patch. Keep `YESTERBOX_ENABLE_ACCOUNT_DELETION` **unset** in
production. This code does not implement a complete data-retention policy or
cloud backup expiration. It does not guarantee that old encrypted Spaces
archives will be deleted or that manual database copies cannot bypass checks.

## Why a second registry is required

`accounts.sqlite3` contains `deleted_account_ids` tombstones. Restoring an
older copy of that database would also restore an older tombstone list. The
new `YESTERBOX_DELETION_REGISTRY_DB` is an **independent SQLite file** that
stores random internal user IDs only. It must survive replacement of the
application's eight SQLite databases. Backup/restore operators must retain
and separately protect it; **do not** use one from a historical snapshot.

Before deletion starts, `account_delete.delete_account()` marks the user
`deleting` and records the ID in the independent registry. If the registry
cannot be updated, cleanup stops and account access remains disabled.
An authorized operator must diagnose/reconcile before retrying cleanup.

## Configuration prerequisites before enabling deletion

- Provide a **separate persistent host directory or volume**, not the
  `yesterbox-data` Docker volume, and mount it into the API container.
- Restrict directory permissions to `0700` and the registry file to `0600`.
- Set `YESTERBOX_DELETION_REGISTRY_DB` to its absolute in-container file path.
- Preserve a separately encrypted, access-controlled off-host copy of this
  registry; NEVER restore it backward with the application SQLite snapshots.
- Initialize it from the trusted CURRENT `accounts.sqlite3`, not an old
  snapshot, with the following CLI. Use paths available in the same runtime:

  ```sh
  python -m tools.backup_sqlite seed-deletion-registry \
    --current-accounts-db /path/to/current/accounts.sqlite3 \
    --deletion-registry /path/to/separate/deletion_registry.sqlite3
  ```

- Confirm worker and Gmail in-flight write fencing, unowned legacy data
  attribution, off-site Spaces lifecycle and recovery runbook separately.
  No account deletion should be enabled until these checks pass.

## Restoring a backup

Stop API and worker for coordinated recovery. Keep the independent registry
available. This command **only stages** a restore and never overwrites live DBs:

```sh
python -m tools.backup_sqlite restore-staging /path/to/snapshot \
  --dest /path/to/new/staging-dir \
  --deletion-registry /path/to/separate/deletion_registry.sqlite3
```

Staging fails if the registry is absent/corrupt, the snapshot would lose any
existing tombstone, or any known account-owned table contains records for a
deleted ID. It does not automatically scrub an older backup; operators must
reconcile offline before any production promotion. Manual `cp`/container-volume
replacement bypasses this tool. Production runbooks must explicitly forbid it.

## Local backup retention (not Spaces)

`--keep` preserves a minimum number of newest verified local snapshots.
`--max-age-days` can additionally prune verified snapshots older than the
specified age, **without pruning within the minimum newest set**. It only
runs after a new backup succeeds. Example:

```sh
python -m tools.backup_sqlite backup --dest /path/to/local-snapshots \
  --require-all --keep 7 --max-age-days 30
```

This does not inspect or remove already-uploaded encrypted archives in
DigitalOcean Spaces. Inspect the actual Spaces upload/retention process before
claiming a retention policy. The legacy `assessments` database is not among
the eight DBs supported by this backup tool and needs separate attribution
and lifecycle policy. Security events likewise lack reliable user ownership.
