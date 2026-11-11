# Deletion registry: development and disaster-recovery runbook

**Not production-approved by itself.** Do not enable `YESTERBOX_ENABLE_ACCOUNT_DELETION`
until independent registry storage, off-site permissions, backup retention,
Gmail-write fencing, and legacy data policies have been tested end-to-end.

## Design

- First suspend the account, then verify the whole off-site registry, then
  write the local tombstone, then append a **unique** object under
  `deletion-registry/v1/<SHA256-internal-user-id>/<random-UUID>`.
- Read back and verify the exact new object. **Only then** can permanent
  cleanup begin. A remote failure leaves the account disabled with its data
  still present (or, after interruption, in an operator-recoverable state).
- Operations never remove, replace, list, or expose Gmail messages or drafts.
- If remote history is missing any local tombstones, fail closed. Never
  silently reconstruct off-site history from an old backup.
- Before restoring an old snapshot, independently recover/reconcile all
  remote deletions, then stage the restore with off-site verification enabled.

## API-only production wiring (still not approved for activation)

`deploy/compose.production.yaml` mounts a dedicated host directory **only into
`api`** at `/app/.deletion-registry` and reads a root-controlled, API-only
credentials file. The worker does not receive these credentials or the mount.

### Before changing the live Compose checkout

The backup timer also invokes production Compose commands. **Do not** update
`/opt/yesterbox/app` until the two non-secret Compose variables below and
both host paths have been prepared. Otherwise even `docker compose stop` from
the backup service can fail during interpolation. Do not merge or deploy the
account-deletion implementation during this preparation phase.

On the production host, after independently checking `/opt/yesterbox` and the
existing secret-file directory, prepare the paths (this does not alter the
running containers):

```sh
sudo install -d -m 755 -o root -g root /opt/yesterbox/protected
sudo install -d -m 700 -o 10001 -g 10001 /opt/yesterbox/protected/deletion-registry
if ! sudo test -e /opt/yesterbox/secrets/deletion-registry.env; then
  sudo install -m 600 -o root -g root /dev/null /opt/yesterbox/secrets/deletion-registry.env
fi
sudo nano /opt/yesterbox/secrets/deletion-registry.env
sudo chmod 600 /opt/yesterbox/secrets/deletion-registry.env
```

Enter the following into the **secret** file, substituting the actual
private bucket name and the dedicated **bucket-scoped** access key. Never
paste these values in chat or add them to Git. Do not use the ordinary backup
uploader key or the temporary full-access lifecycle key.

```dotenv
AWS_ACCESS_KEY_ID=<DEDICATED_REGISTRY_ACCESS_KEY_ID>
AWS_SECRET_ACCESS_KEY=<DEDICATED_REGISTRY_SECRET_KEY>
YESTERBOX_DELETION_REGISTRY_DB=/app/.deletion-registry/registry.sqlite3
YESTERBOX_OFFSITE_DELETION_BUCKET=<ACTUAL_PRIVATE_REGISTRY_BUCKET_NAME>
YESTERBOX_OFFSITE_DELETION_ENDPOINT=https://nyc3.digitaloceanspaces.com
YESTERBOX_OFFSITE_DELETION_REGION=nyc3
```

Ensure the secret file remains root-owned and mode `0600` after editing.
In the existing `/opt/yesterbox/app/.env.production.local`, add these
**non-secret** interpolation variables (without changing other settings):

```dotenv
YESTERBOX_OFFSITE_DELETION_ENV_FILE=/opt/yesterbox/secrets/deletion-registry.env
YESTERBOX_DELETION_REGISTRY_HOST_DIR=/opt/yesterbox/protected/deletion-registry
```

Keep `YESTERBOX_ENABLE_ACCOUNT_DELETION=0` (or unset). Do not place registry
credentials directly into `.env.production.local`: that file is also passed
to the worker. Use `docker compose ... config --quiet` for validation; an
unredacted `config` or `docker inspect` can expose secrets, so never share it.

The local registry database must be initialized **using the trusted CURRENT
live accounts database**, with mode `0600`, before any deletion request is
permitted. Initialization and off-site reconciliation must be done in a
controlled staging/test procedure, not by blindly restoring an old registry.

Configure the **API process only** with:

- `YESTERBOX_DELETION_REGISTRY_DB=/app/.deletion-registry/registry.sqlite3`
- `YESTERBOX_OFFSITE_DELETION_BUCKET=<private bucket>`
- `YESTERBOX_OFFSITE_DELETION_ENDPOINT=https://nyc3.digitaloceanspaces.com`
- `YESTERBOX_OFFSITE_DELETION_REGION=nyc3`
- Credentials discoverable using the standard Boto3 credential provider chain.
  Use a dedicated key scoped to the registry bucket if possible. Do not put
  secrets in Git or bundle them in a database backup. If using a credentials
  file, mount it read-only with permissions readable only by the API user.

**The Compose declarations alone do not initialize the directory or verify
network access.** Do not turn on account deletion until the deployment
configuration, owner permissions (0700 directory, 0600 SQLite file), and
live/restore paths are reviewed and tested. Keep the local registry outside
the regular database volume, outside `production/` backup snapshots, and
retained across API container recreation.

The active 30-day Spaces expiration rule on `production/` must not include
`deletion-registry/v1/`. Prefer a separately administered private bucket
with independent credentials and a restrictive no-expiration policy.
If an uploader key has Delete permission, it is **not immutable storage**;
operational access controls and independent backups are still required.

## Initial deployment

1. Take a verified, encrypted backup and review application changes.
2. Create a new restricted registry directory on the host, owned by UID 10001.
3. Seed the registry **only from current trusted accounts DB** using
   `tools/backup_sqlite.py seed-deletion-registry`; do not seed from an old
   snapshot if current registry history could exist elsewhere.
4. Independently verify that every seeded local deletion marker is present
   off site, or explicitly publish missing markers under operator supervision
   after reviewing the current live DB. There is no automatic mass-republish.
5. Test disconnected Spaces, a lost server, restoring a pre-deletion snapshot,
   and loss of one remote object. Deletion must fail closed.
6. Verify the production image imports both registry modules. The earlier
   Python unit tests do **not** substitute for a Docker build check.

## Recovery after losing the server

1. Bring a clean recovery host up without starting any API/worker writes.
2. Supply verified independent registry credentials and a trusted off-site
   bucket configuration. Do not recover the registry from the old backup.
3. Create a fresh, private local registry database (0600) in an independent
   0700 directory only after verifying the remote authority is correct.
4. Run `reconcile_local_registry(registry=<path>)` from
   `tools.offsite_deletion_registry`. **If remote is unavailable, abort.**
   Reconciliation fails if any existing local marker is missing remotely.
5. Use `backup_sqlite.py restore-staging --verify-offsite --deletion-registry
   <independent-file>` to check the intended backup. In `YESTERBOX_ENV=production`,
   off-site verification is mandatory even without the explicit flag.
6. Do not manually copy old database files into the live volume; that bypasses
   the staging safety checks. Restore only clean post-deletion snapshots or
   perform an independently reviewed data scrub if old backups are needed.
7. Resume the API and worker only after verification and operator approval.

**Limitations:** This architecture verifies objects through the same Spaces
credential that can write them; it does not provide cryptographically
anchored, immutable, cross-provider anti-rollback protection. A compromised
admin/key could delete all remote records, and an empty wrong bucket could be
mistaken for an unused registry during a total-loss recovery. A separate
signed genesis/checkpoint and a no-delete retention authority are recommended
before offering legal erasure guarantees. Account deletion remains disabled.
