# Fix #3K staging rehearsal — synthetic data only

**Do not run this against the production droplet, real Gmail accounts, or the
`yesterbox-deletion-registry` bucket.** The rehearsal uses temporary SQLite
files, synthetic identities, a separate passphrase-protected test signing key,
and an in-memory fake versioned Spaces service. All resources are disposed
of by pytest.

On the Mac, from the `fix/deletion-aware-recovery` branch:

```bash
python3 -m pytest \
  tests/test_account_delete.py::test_operator_cli_end_to_end_and_old_backup_restore_rejected \
  -v
python3 -m pytest tests/test_account_delete.py tests/test_offline_deletion_checkpoint.py \
  tests/test_deletion_disaster_recovery_rehearsal.py -q
python3 -m pytest tests/ -q
```

The test must demonstrate, in order:

1. A snapshot containing a synthetic active account is created **before** deletion.
2. A CSRF-protected authenticated request returns HTTP **202 pending**, disables
   the account, but leaves its credentials and account-owned records intact.
3. The operator CLI exports a private pending request from the live synthetic
   database; the signing workstation checkpoint includes the published marker.
4. The actual operator `approve` and `finalize` CLI handlers verify a fresh
   signed receipt; the target account is cleaned up, and a second synthetic
   account is untouched.
5. Replaying the receipt is rejected.
6. A restore attempt of the pre-deletion snapshot is rejected, leaving **no**
   staged restore directory. The independent signed checkpoint is required.

The existing tests additionally verify invalid signatures/nonces, expiry,
remote outages, removed version history, missing registry, failed Google token
revocation, Gmail write fencing, and a partial-cleanup failure that remains
blocked pending operator reconciliation.

## Launch gates not demonstrated by this test

- Full Docker Compose API/worker deployment with separate volumes, API-only
  registry credentials, and an approved synthetic environment; this fixture
  is an in-process app, not an actual deployment.
- Frontend must display **pending operator approval**, not **account deleted**,
  on HTTP 202 and give the user an accurate support/reconciliation channel.
- The Mac's *real* signing key and initial `anchor-000000.json` must remain
  outside the staging test, server, code repo, and Docker context.
- A recovery operator must possess the newest independently retained offline
  checkpoint chain; a valid older chain does not prove recent completeness.
- Production registry initialization, credential mounts, backups, and the 30
  unowned assessment-cache records need a separately reviewed rollout.
- Manual approval introduces a real deletion-delay obligation: establish an
  operational SLA and escalation path before offering user deletion.

Keep `YESTERBOX_ENABLE_ACCOUNT_DELETION=0` in production until every launch
condition is satisfied, including review of the remaining incomplete-cleanup
reconciliation path.
