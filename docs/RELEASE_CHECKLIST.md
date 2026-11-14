# Yesterbox 2.0 — production release checklist

This is an **operator checklist, not an automated deployment authorization**. Record evidence (commit, CI URL, timestamp, approved operator) without publishing secrets or user data. The original source-branch audit was performed at `bb3bd08`; rerun all checks against the final release commit.

## A. Code freeze and tests

- [ ] Pull or merge the final reviewed branch into `main` only after all required approvals; ensure a clean tree.
- [ ] `bash tools/verify_release_candidate.sh` passes on the full checkout (Python, Node, Docker required).
- [ ] `python3 -m pytest tests/ -q` passes on the intended commit.
- [ ] `cd frontend && npm ci && npm test && npm run test:ui && npm run build` passes.
- [ ] Playwright Chromium browser suite passes (`npm run test:e2e`) against **mocked** APIs.
- [ ] `docker build -f deploy/Dockerfile -t yesterbox-release-check .` passes and registry modules import.
- [ ] `python3 -m tools.release_readiness` reports source files present.
- [ ] `python3 check_for_sending_code.py` and any other no-send contract checks pass.
- [ ] The synthetic evaluation dataset validates. Record a **real** model-run report separately; do not present synthetic labels as model performance.
- [ ] Check that secrets are not in tracked files, GitHub Actions output, screenshots, or the release archive.

## B. Production preparation — no destructive commands here

- [ ] Confirm latest production backup is encrypted, uploaded, downloaded, and integrity-verified.
- [ ] Confirm Spaces `production/` retention policy is 30 days and the deletion-registry bucket is unaffected.
- [ ] Confirm versioning on the **separate** `yesterbox-deletion-registry` bucket remains enabled.
- [ ] Confirm independent signed checkpoint baseline and private signing-key backup are preserved off-server.
- [ ] Compare complete `deploy/Caddyfile`, `deploy/Dockerfile.edge`, Compose, secret mounts, and reverse-proxy trust with production; these were absent from the **filtered audit ZIP**.
- [ ] Review root-only credentials files and user `10001` registry mount (`0700`); do not paste keys into chats/logs.
- [ ] Keep `YESTERBOX_ENABLE_ACCOUNT_DELETION=0` unless **every** operator approval and recovery prerequisite is independently satisfied.
- [ ] Run `docker compose --env-file .env.production.local -f deploy/compose.production.yaml config --quiet` on server, ensuring the compose variables are populated and no secrets are printed.
- [ ] Plan database migration/maintenance window, worker stop/restart order and exact rollback. Do not restore an old backup that would violate the deletion registry.
- [ ] Decide whether the 30 unowned legacy assessment records can be retired under [the separate runbook](legacy-assessment-cache-retirement.md); do not delete a live cache still used by old code.

## C. Controlled deployment (operator action)

- [ ] Do a dry-run of the production deployment procedure (`deploy/deploy-production.sh --dry-run`). It validates the Compose file and reports whether the worker is running; a real run stops and restarts the worker itself.
- [ ] Obtain a maintenance window, record the previous verified image/commit and backup ID, then deploy `main` using approved infrastructure runbook.
- [ ] Verify API and edge healthy and worker processing jobs after restart; inspect logs for errors without exposing private mail.
- [ ] Perform a real OAuth sign-in using an explicitly designated test Gmail account.
- [ ] Verify inbox listing, assessment, request extraction, preview, edit/autosave, regeneration, Gmail draft **create and update** without sending, and stale-conversation handling.
- [ ] Verify account-data export and Google disconnect on a disposable test account; reconnect afterward if needed.
- [ ] Verify quota accounting, metrics, authentication isolation, CSRF, Caddy HTTPS, security headers, backup timer and monitoring.
- [ ] If deletion is still disabled, confirm UI does not show the option, backend returns 503, and README says deletion is not available.
- [ ] Do **not** exercise real account deletion during ordinary production smoke testing.
- [ ] Document results and known limitations; tag and publish the release only after these checks are signed off.

## D. Scope boundary: account deletion

Account deletion has a two-stage `202 Accepted` response and requires an offline-signed checkpoint/operator receipt. It is **not** completed by the initial browser request. If left disabled, the release may still be considered **feature-complete for the explicitly scoped portfolio demo**, but must not claim production account deletion capability. See [checkpoint-gated workflow](checkpoint-gated-account-deletion.md) and [disaster recovery rehearsal](deletion-registry-disaster-recovery-rehearsal.md).

## E. Evidence / release record

| Item | Record after verification |
| --- | --- |
| Release commit / tag | Pending |
| Python + frontend + browser CI | Pending |
| Docker / Compose validation | Pending |
| Real model evaluation report | Pending |
| Production backup and rollback evidence | Pending |
| Live Gmail drafts-only smoke test | Pending |
| Release decision and operator | Pending |

**Nothing in this file indicates that the unchecked steps have been performed.**
