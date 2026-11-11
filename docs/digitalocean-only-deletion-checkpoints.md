# Fix #3J — DigitalOcean-only signed offline deletion checkpoints

This replaces the proposed AWS Object Lock integration with a simpler **operator-held
checkpoint**, kept on a trusted Mac or encrypted removable storage **outside the
DigitalOcean account, production droplet, Git repository, and automated backups**.

**This does not implement immutable remote storage. Do not enable automated
account deletion based on this patch alone.** Its security boundary is the
independently retained latest signed checkpoint; deletion records created since
that checkpoint cannot be detected if *all* their versions are permanently
erased before the next offline checkpoint.

## What is protected

- Existing DigitalOcean Spaces bucket: `yesterbox-deletion-registry`, versioning
  enabled, no expiration policy. `tools/offsite_deletion_registry.py` rejects
  delete markers, overwritten versions, corruption and incomplete listings.
- Each offline checkpoint contains SHA-256 digests of random internal user IDs,
  not email addresses, tokens, or message contents.
- The checkpoint is Ed25519-signed by a passphrase-protected private key that
  **never goes onto the production server or its backup**.
- Every checkpoint includes the previous checkpoint's SHA-256 hash, creating
  an ordered chain. Checkpoints are written with exclusive create (no replace).
- Production `restore-staging` now refuses to proceed without a signed offline
  checkpoint directory and live Spaces history reconciliation. The directory
  supplied for restoration needs only `checkpoint-public.pem` and the
  `anchor-*.json` files, **not** the private key.
- A discrepancy between the most recent trusted checkpoint and all historical
  remote versions fails closed. This is a recovery validation, not a promise
  that all possible attacks or simultaneous deletions are prevented.

## Trusted Mac setup (one time)

Create a **separate, bucket-scoped Read-only key** for the registry bucket in
DigitalOcean. Never reuse or copy the server's Read/Write/Delete registry key.
Do not put credentials in shell history, Git, or chat messages.

```bash
cd ~/Developer/"Portfolio Projects"/yesterbox-gmail
python3 -c 'import boto3, cryptography; print("Dependencies: PASS")'
# If needed, install into a Mac virtual environment:
# python3 -m pip install 'boto3>=1.35,<2' 'cryptography>=42,<47'

mkdir -p -m 700 "$HOME/.local/share/yesterbox-deletion-checkpoints"
chmod 700 "$HOME/.local/share/yesterbox-deletion-checkpoints"

# The following `read` syntax is for Zsh on macOS.
read -r 'AWS_ACCESS_KEY_ID?Read-only Spaces Access Key ID: '
read -rs 'AWS_SECRET_ACCESS_KEY?Read-only Spaces Secret Key: '
echo
export AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY
export YESTERBOX_OFFSITE_DELETION_BUCKET=yesterbox-deletion-registry
export YESTERBOX_OFFSITE_DELETION_ENDPOINT=https://nyc3.digitaloceanspaces.com
export YESTERBOX_OFFSITE_DELETION_REGION=nyc3

python3 -m tools.offline_deletion_checkpoint keygen \
  --directory "$HOME/.local/share/yesterbox-deletion-checkpoints"

# ONLY when account deletion has never been enabled and the bucket has no
# deletion records (as independently verified by the operator):
python3 -m tools.offline_deletion_checkpoint init \
  --directory "$HOME/.local/share/yesterbox-deletion-checkpoints"

python3 -m tools.offline_deletion_checkpoint verify \
  --directory "$HOME/.local/share/yesterbox-deletion-checkpoints"

unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY \
  YESTERBOX_OFFSITE_DELETION_BUCKET \
  YESTERBOX_OFFSITE_DELETION_ENDPOINT \
  YESTERBOX_OFFSITE_DELETION_REGION
```

Back up the entire directory to a **separately encrypted, offline location**
(e.g. encrypted external drive). Never upload the encrypted signing private key
or passphrase to the registry bucket, production droplet, or GitHub. Record the
**latest sequence number** outside DigitalOcean; restore operators must reject
older subsets of the archive and compare against the latest trusted copy.
If signing keys or passphrase are lost, halt and review the recovery procedure;
**do not make a fresh genesis checkpoint**.

## After a deletion (for future operator-managed workflows)

Using the Mac and read-only Spaces credentials, run:

```bash
python3 -m tools.offline_deletion_checkpoint checkpoint \
  --directory "$HOME/.local/share/yesterbox-deletion-checkpoints"
python3 -m tools.offline_deletion_checkpoint verify \
  --directory "$HOME/.local/share/yesterbox-deletion-checkpoints"
```

Immediately preserve this newest checkpoint on separately protected storage.
**Do not activate self-service account deletion** while checkpointing remains
manual: a deletion can finish before the offline anchor is updated. A future
manual approval stage or independent synchronous authority is required for
strong erasure guarantees.

## Disaster recovery / staging

Always work in an isolated recovery environment with services stopped. First
restore the latest **trusted** signed checkpoint directory from offline
storage, copying only `checkpoint-public.pem` and `anchor-*.json` to the
isolated verifier. Do not copy `checkpoint-private.pem`.

The stage command requires credentials that can read Spaces **version history**,
the separately reconstructed local registry, and an independently verified
backup snapshot. It must never run on or overwrite live application storage.

```bash
YESTERBOX_ENV=production python3 -m tools.backup_sqlite restore-staging \
  /SAFE/VERIFIED/SNAPSHOT-DIRECTORY \
  --dest /SAFE/NEW/STAGING-DIRECTORY \
  --deletion-registry /SAFE/INDEPENDENT-REGISTRY/registry.sqlite3 \
  --verify-offsite \
  --offline-checkpoint-dir /SAFE/OFFLINE-CHECKPOINT-VERIFICATION
```

The recovery code refuses to stage if the latest signed checkpoint is missing,
a signature or hash link is invalid, or Spaces records are missing or newer than
the anchored history. The *current* version-aware Spaces registry remains
necessary; this patch does not replace it.

## Remaining limitations / launch gate

1. The application key can still delete every Spaces version. The offline copy
   detects only deletions recorded **at or before its latest checkpoint**.
2. The operator must independently retain the **latest checkpoint**, not an
   earlier valid signed chain. Losing or selecting an old checkpoint permits
   undetected rollback of later records.
3. Regular self-service deletion requires a synchronous, separately protected
   acknowledgment/anchor or operator-led deletion completion. This patch does
   not add that mechanism.
4. Production initialization/migration, live recovery rehearsal, and retirement
   of the 30-record legacy assessment cache are still outstanding.
5. Continue `YESTERBOX_ENABLE_ACCOUNT_DELETION=0` until these issues are
   explicitly addressed and end-to-end tests are verified.
