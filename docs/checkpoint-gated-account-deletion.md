# Fix #3K — Operator-approved, checkpoint-gated account deletion

**Development-only. Do not enable `YESTERBOX_ENABLE_ACCOUNT_DELETION` or merge
this branch into production until a complete staging rehearsal, UI contract
review, and manual recovery procedure are approved.** No AWS account is needed.

## Two-stage safety barrier

1. An authenticated user submits the existing typed `DELETE MY ACCOUNT` request
   with CSRF protection. The HTTP endpoint now returns **202 Accepted** with
   `pending_operator_approval: true`, NOT `deleted: true`. The app sets
   `users.deletion_state='deleting'` under the cross-process Gmail-write fence,
   creates a random 256-bit pending-request nonce, reconciles existing Spaces
   history, records the internal ID in the local registry, and publishes and
   reads back its versioned deletion marker. Sessions are invalidated and jobs
   canceled. **Credentials and account-owned records remain pending**.
2. An authorized operator exports the server-generated pending request, checks
   the user request through an independent channel, and transfers the request
   securely to a trusted Mac. The pending request contains only the random
   internal user ID, nonce, timestamp, schema, and purpose; no OAuth secrets.
3. On the Mac (with bucket-scoped **read-only** Spaces credentials), the
   operator creates a **new** signed offline checkpoint using
   `python -m tools.offline_deletion_checkpoint checkpoint --directory ...`
   and verifies it. It must contain the pending user ID digest. The signer
   then runs `python -m tools.deletion_approval approve --directory ...
   --request /SAFE/pending.json --output /SAFE/receipt.json`. A private signing
   key NEVER leaves the Mac.
4. Production has a **pinned public key**, its SHA-256 fingerprint from a
   root-owned configuration, and an encrypted/controlled receipt transfer.
   `finalize` verifies the Ed25519 signature, request ID + nonce, a strict
   15-minute authorization lifetime, a **post-genesis** signed checkpoint,
   user inclusion, bucket/endpoint/prefix, and **exact equality** to the full
   version-aware Spaces history. It verifies the local independent registry
   before consuming the one-time pending state and doing any irreversible
   account-owned cleanup.
5. If any check fails, destructive cleanup is blocked; the account stays
   disabled. The operator must investigate before another attempt. If a
   process crashes after the approval is consumed, the state remains
   `finalizing` and is **not automatically retried**; reconcile using a
   separately reviewed procedure. Never unset the state or manually invoke
   `_sweep_owned` to bypass approval.

**Independent history requirement:** The latest signed checkpoint and chain
must remain on protected offline storage beyond production droplet/database
backups, with a second encrypted offline copy. A valid earlier checkpoint
is *not* proof that a newer one didn't exist. The operator must verify the
latest known sequence from a separate trusted record.

## Production configuration (later, not now)

- Existing private registry mount: `/app/.deletion-registry` inside the API;
  `/opt/yesterbox/protected/deletion-registry` on the host.
- A copy of **only** `checkpoint-public.pem` must be placed at
  `/app/.deletion-registry/checkpoint-public.pem` and kept distinct from the
  Mac-held signing key. Never transfer `checkpoint-private.pem` to production.
- Set these two variables in the **API-only**, root-owned
  `deletion-registry.env` file, not the worker configuration:

  ```dotenv
  YESTERBOX_DELETION_SIGNER_PUBLIC_KEY=/app/.deletion-registry/checkpoint-public.pem
  YESTERBOX_DELETION_SIGNER_PUBLIC_SHA256=<sha256-hex-of-the-exact-public-pem-file>
  ```

- `YESTERBOX_DELETION_SIGNER_PUBLIC_SHA256` must be pinned in a root-controlled
  env file. This prevents a writable public-key file in the application mount
  from silently being substituted without also changing trusted config.
- `deploy/Dockerfile` copies `tools/deletion_approval.py` and
  `tools/offline_deletion_checkpoint.py` into the image; restrictive
  `.dockerignore` must explicitly allow **both** modules as well. No signing
  private key, checkpoint archive, credentials, or pending approvals should
  ever enter the Docker build context.
- Keep `YESTERBOX_ENABLE_ACCOUNT_DELETION=0` until server-side operator flow
  and frontend messaging are verified against the new `202` API contract.
- Do not run operator `finalize` against real users until a staged data-deletion
  test proves pending state, registry preservation, provider fencing, complete
  cleanup, and recoverability with an offline checkpoint.

## Example CLI contract (isolated staging only)

On a staging server with a synthetic user, run the request-export command
inside the API container with its existing environment and a private output
file. Do **not** supply a user ID from an unauthenticated caller:

```sh
python -m tools.deletion_approval request --user-id INTERNAL_ID --output /PRIVATE/pending.json
```

Transfer this *request file only* securely to the Mac; never copy `accounts.sqlite3`
for the approval workflow. On the Mac, after fetching complete remote history
with the read-only key and creating the newest checkpoint:

```sh
python -m tools.deletion_approval approve \
  --directory "$HOME/.local/share/yesterbox-deletion-checkpoints" \
  --request /PRIVATE/pending.json \
  --output /PRIVATE/signed-approval.json
```

Transfer only `signed-approval.json` to the staging API runtime. Run the
operator-only finalization command there:

```sh
python -m tools.deletion_approval finalize --receipt /PRIVATE/signed-approval.json
```

These paths are examples. Do not copy the private signing key to the server or
expose any operator tool as an HTTP route. The normal user endpoint only
**prepares** the deletion.

## Known limitations and remaining launch gates

- Manual approvals mean accounts can remain inaccessible but undeleted until
  an operator acts. The product must accurately explain the pending state and
  publish a support/reconciliation policy; no misleading "deleted" success.
- The data copy held while pending deletion is still subject to retention and
  privacy policy. This is not a substitute for compliant deletion SLAs.
- The 30 historical unowned `assessments` records must be retired under the
  separate approved cleanup runbook, not silently attributed to a user.
- A compromised Mac signing key or an attacker controlling both root-owned
  deployment config and the registry can defeat the trust boundary; back up
  and protect the Mac's signing keys and checkpoint chain independently.
- This does **not** create immutable Spaces object storage. Version history,
  signature checks, and independent offline retention are cumulative controls.
- Approved receipts are **one-time**, bound to the request and 15-minute
  window. If a process crashes during cleanup, do not restart blindly.
