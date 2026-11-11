# Fix #3I — Offline account-deletion disaster-recovery rehearsal

**Development-only. Account deletion must remain disabled in production.**

Run from your Mac on branch `fix/deletion-aware-recovery` after applying Fix #3H:

```sh
python3 -m pytest tests/test_deletion_disaster_recovery_rehearsal.py -q
python3 -m pytest tests/test_offsite_deletion_registry.py tests/test_backup_sqlite_phase31b.py -q
python3 -m pytest tests/ -q
```

The rehearsal uses disposable SQLite fixtures and an in-memory mock of a
versioned Spaces bucket. It does **not** access Gmail, OpenAI, live production
volumes, or real Spaces. It never restores anything into production.

Expected behavior: a backup predating an acknowledged deletion is refused;
recovering from a missing host-local registry reconstructs history from
versioned remote objects; a clean post-deletion snapshot may be staged;
remote outages and delete markers abort the restore; a surviving local record
catches missing remote history.

## Known attack not solved by versioning

The last test deliberately demonstrates a safety gap: after a total host loss,
if **all versions** of **all** remote deletion records are also permanently
removed, a freshly created empty local registry and an empty remote listing
can look like a genuinely unused installation. With no independent anchor,
`restore-staging` cannot distinguish these situations. A passing rehearsal
suite **does not** mean account deletion is ready for production.

## Required next control: independent immutable deletion authority

Before enabling deletion, add an independently administered append-only,
versioned, tamper-resistant copy. One practical choice is Amazon S3 Object
Lock in **COMPLIANCE** mode, in a separate AWS account, with per-object
retention exceeding the maximum permitted database recovery horizon. Keep a
read-only recovery role and a narrowly scoped publisher identity; do not give
production keys `DeleteObject`, `DeleteObjectVersion`, or any retention bypass
permissions. Each deletion must be synchronously confirmed in the immutable
authority *before* destructive cleanup; recovery must verify the immutable
authority **before** accepting Spaces history or staging SQLite. If any
provider, credentials, policy, or integrity check is unavailable, deny deletion
and deny restore.

AWS Object Lock is a separate paid cloud capability; using Spaces versioning
alone is not equivalent to it. Retention length and handling of pseudonymous
account IDs require an explicit data-retention policy. Never claim that a
plain offsite backup or a periodic snapshot alone closes this race.

## Production change controls

- Do not run these tests against production user data.
- Do not invoke the actual deletion API to test recovery.
- Do not merge or deploy the deletion feature branch until a real immutable
  authority is integrated and re-tested in a separate staging environment.
- Retiring the 30-row legacy cache is a separate, controlled post-deployment
  operation; leave that file untouched until the new multi-user code is live.
