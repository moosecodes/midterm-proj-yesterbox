# Account-deletion Gmail-write fence (Fix #3F)

**Status: development only. Do not enable account deletion in production.**

## Contract

- Only account-owned Gmail draft `create` and `update` endpoints use a provider write; neither endpoint sends email.
- An API operation holds an exclusive **per-account POSIX file lock** from immediately before Gmail preflight/ledger reservation through the provider write and `saved`/`uncertain` ledger result.
- Deletion must acquire the **same lock** before committing `users.deletion_state='deleting'`. A prior Gmail write can finish while deletion is waiting, but **no Gmail draft write can continue after the deletion-state barrier commits**.
- The lock is released promptly after the state change; later operations acquire it, re-check current account/tombstone status, and fail before calling Gmail.
- File locks live under `.gmail-write-fences/` alongside `YESTERBOX_ACCOUNTS_DB`, which is already mounted on the API's persistent `yesterbox-data` volume. The directory must have no group/other permissions. The lock files must be private regular files (no symlinks/hardlinks).
- **Never unlink a lock file** while API processes are running. An OS advisory lock is associated with an inode; unlinking creates a second lock identity and breaks mutual exclusion.
- An interrupted process automatically releases its OS advisory lock. A lock busy beyond 15 seconds makes the pending request fail closed; deletion does not change the account state and can be retried safely. Do not retry Gmail `drafts.create` when its outcome is uncertain.
- Account-owned worker `finish_job`/`retry_job` now use the accounts database write scope and refuse to persist after deletion begins. Legacy ownerless jobs retain existing behavior.

## Deployment boundary

All API processes must share **the same underlying accounts database and lock-directory filesystem**, with reliable OS `flock` semantics. This holds for multiple workers on one host sharing the existing Docker volume. **Do not deploy API instances on separate hosts with separate volumes** without first replacing the local advisory lock with a distributed, fenced write coordination system.

This protection covers the tenant API's Gmail draft writes; stand-alone CLI tools that use other credentials are outside this API account-deletion path. Background worker Gmail reads may already be in progress when deletion is requested, but account-owned result/usage persistence is fenced; any additional external API cancellation needs a separate design.

## Validation

Run on the Mac in the feature branch:

```bash
python3 -m pytest tests/test_account_gmail_write_fence.py tests/test_account_delete.py tests/test_draft_review.py tests/test_existing_gmail_draft_update.py tests/test_api_jobs.py tests/test_worker_heartbeat.py -q
python3 -m pytest tests/ -q
```

The new tests simulate overlapping Gmail create/update and account deletion, require the deletion barrier to wait, verify later Gmail writes are rejected, test cross-process `flock`, unavailable lock safety, and worker result/retry suppression. They do not call Gmail or DigitalOcean Spaces.

**Still pending:** independently anchored/immutable off-site deletion-history recovery, unowned legacy assessment disposition, full disaster-recovery rehearsal, and controlled deployment. Production deletion remains disabled.
