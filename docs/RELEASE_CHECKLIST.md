# Yesterbox 2.0 — production release checklist

This is an **operator checklist, not an automated deployment authorization**. Record evidence (commit, CI URL, timestamp, approved operator) without publishing secrets or user data. The original source-branch audit was performed at `bb3bd08`; rerun all checks against the final release commit.

## A. Code freeze and tests

- [ ] Pull or merge the final reviewed branch into `main` only after all required approvals; ensure a clean tree.
- [ ] `bash tools/verify_release_candidate.sh` passes on the full checkout (Python, Node, Docker required).
- [ ] `python3 -m pytest tests/ -q` passes on the intended commit.
- [ ] `ruff check .` passes.
- [ ] `cd frontend && npm ci && npm run lint && npm run format:check && npm test && npm run test:ui && npm run build` passes.
- [ ] Playwright Chromium browser suite passes (`npm run test:e2e`) against **mocked** APIs.
- [ ] `docker build -f deploy/Dockerfile -t yesterbox-release-check .` passes and the API and worker modules import.
- [ ] `python3 -m tools.release_readiness` reports source files present.
- [ ] `python3 legacy/check_for_sending_code.py` and any other no-send contract checks pass.
- [ ] The synthetic evaluation datasets validate. Real-run results are recorded in `docs/EVALUATION.md`; rerun both evaluations after any change to prompts, the model or the reply pipeline, and do not present synthetic labels as model performance.
- [ ] `LICENSE`, `CHANGELOG.md` and the three screenshots in `docs/screenshots/` are present and contain no personal data.
- [ ] Check that secrets are not in tracked files, GitHub Actions output, screenshots, or the release archive.

## B. Production preparation — no destructive commands here

- [ ] Confirm latest production backup is encrypted, uploaded, downloaded, and integrity-verified.
- [ ] Confirm the Spaces `production/` backup retention policy is 30 days.
- [ ] Compare complete `deploy/web.Caddyfile`, `deploy/Dockerfile.web`, `deploy/yesterbox.caddy` (and the installed `/opt/caddy-sites/yesterbox.caddy`), Compose, secret mounts, and reverse-proxy trust with production; these were absent from the **filtered audit ZIP**.
- [ ] Review root-only credentials files; do not paste keys into chats/logs.
- [ ] Run `docker compose --env-file .env.production.local -f deploy/compose.production.yaml config --quiet` on server, ensuring the compose variables are populated and no secrets are printed.
- [ ] Plan database migration/maintenance window, worker stop/restart order and exact rollback.
- [ ] Decide whether the 30 unowned legacy assessment records can be retired under [the separate runbook](legacy-assessment-cache-retirement.md); do not delete a live cache still used by old code.

## C. Controlled deployment (operator action)

- [ ] Do a dry-run of the production deployment procedure (`deploy/deploy-production.sh --dry-run`). It validates the Compose file and reports whether the worker is running; a real run stops and restarts the worker itself.
- [ ] Obtain a maintenance window, record the previous verified image/commit and backup ID, then deploy `main` using approved infrastructure runbook.
- [ ] Verify API and web healthy, the droplet edge serving the domain, and worker processing jobs after restart; inspect logs for errors without exposing private mail.
- [ ] Perform a real OAuth sign-in using an explicitly designated test Gmail account.
- [ ] Verify inbox listing, assessment, request extraction, preview, edit/autosave, regeneration, Gmail draft **create and update** without sending, and stale-conversation handling.
- [ ] Verify account-data export and Google disconnect on a disposable test account; reconnect afterward if needed.
- [ ] Verify quota accounting, metrics, authentication isolation, CSRF, Caddy HTTPS, security headers, backup timer and monitoring.
- [ ] Document results and known limitations; tag and publish the release only after these checks are signed off.

## D. Scope boundary: account deletion

In-app account deletion is not part of this release. Users can disconnect Google and export their data; removing an account's remaining records is a manual operator task. The README must not claim otherwise.

## E. Evidence / release record

Release 2.1.0, 2026-11-14. Times are UTC.

| Item | Record |
| --- | --- |
| Release commit / tag | `v2.1.0` at `a141a7e`. The first `v2.1.0` tag pointed at a commit whose browser tests failed (an out-of-date test); it was moved to the fix before anything was deployed. |
| Python + frontend + browser CI | GitHub Actions on `a141a7e`: CI run 43616808662 and Browser E2E run 43616808652, both passed; Browser E2E on the `v2.1.0` tag also passed. |
| Docker / Compose validation | `deploy/deploy-production.sh --dry-run` passed, then the real run built all three images, replaced api and edge, waited for API health, restarted the worker and passed the HTTPS check. |
| Real model evaluation report | Recorded 2026-11-14 in `docs/EVALUATION.md` (gpt-6-luna; both gates passed) |
| Production backup and rollback evidence | Backup taken immediately before deploy: `yesterbox-backup-20261114T164450678025Z` (8 databases, encrypted, uploaded, download-integrity verified, services restored). The running 2.0.0 images were tagged `rollback-891b6d2`. The rollback was not rehearsed. |
| Live Gmail drafts-only smoke test | Operator-reported pass on 2026-11-14 with a designated test account: sign-in with the new Calendar consent, assessment, reply preview, edit and reload, regenerate, Gmail draft create and update without sending, Calendar availability check, account export. Google disconnect was not run on the production account. |
| Release decision and operator | Released by the project owner on 2026-11-14 after the checks above. |

### Release 2.1.1, 2026-11-14

Sign-in and dependency fixes only; no database or configuration changes. Times are UTC.

| Item | Record |
| --- | --- |
| Release commit / tag | `v2.1.1` at `6246772` |
| Python + frontend + browser CI | GitHub Actions on `6246772`: CI run 43620436426 and Browser E2E run 43620436483, both passed. |
| Deploy | `deploy/deploy-production.sh --dry-run` passed, then the real run. Afterwards the API container reported version 2.1.1, `/health` returned ok, and the api and worker logs showed no errors. The edge container was not recreated because its image did not change. |
| Backup and rollback evidence | Backup taken the same day, about 15 minutes before the deploy, on 2.1.0 code: `yesterbox-backup-20261114T171728296137Z` (8 databases, encrypted, uploaded, download-integrity verified, services restored). The running 2.1.0 images were tagged `rollback-a141a7e`. The rollback was not rehearsed. |
| Live partial-consent sign-in test | Operator-reported on production, 2026-11-14. Signing in with the Calendar permission unticked succeeded and the app opened. A sign-in where Google reported only the identity scopes (no Gmail scopes) was refused with the message asking the user to leave the Gmail permissions ticked, before any token exchange. Not checked: the Calendar panel's wording after unticking. Known rough edge: the refusal is shown as a raw JSON error page, not inside the app. |

### Release 2.1.2, 2026-11-15

Friendlier sign-in and connection errors, readable Metrics durations, and `gmail_auth` plus the no-send guard moved into `legacy/`. No database or configuration changes. Times are UTC.

| Item | Record |
| --- | --- |
| Release commit / tag | `v2.1.2` at `95a15b3` |
| Python + frontend + browser CI | GitHub Actions on `95a15b3`: CI and Browser E2E both passed. |
| Deploy | `deploy/deploy-production.sh --dry-run` passed, then the real run. Afterwards all three containers were up, the API container reported version 2.1.2, `import legacy.gmail_auth` worked in the image, and `/health` returned ok. It was run with `sudo`, which made `git fetch` run as root, so the deploy key was supplied through `GIT_SSH_COMMAND`. The script now refuses to run as root; run it as the deploy user. |
| Backup and rollback evidence | Backup taken immediately before the deploy on 2.1.1 code: `yesterbox-backup-20261115T170847879555Z` (encrypted, uploaded, services restored). The running 2.1.1 images were tagged `rollback-6246772`. The rollback was not rehearsed. |
| Live checks | Operator-reported: the Metrics page showed the median as `11.1s` and the p95 as `2h 21m`. Opening `/?auth_error=gmail_permissions` signed out removed the code from the address but showed no message that the operator could see; the message was rendered below the button in low-contrast text. Fixed in 2.1.3. |

### Release 2.1.3, 2026-11-15

Frontend only: the sign-in error is a visible notice above the button. No database or configuration changes. Times are UTC.

| Item | Record |
| --- | --- |
| Release commit / tag | `v2.1.3` at `99dd662` |
| Python + frontend + browser CI | GitHub Actions on `99dd662`: CI and Browser E2E both passed (operator-reported). |
| Deploy | `deploy/deploy-production.sh --dry-run` passed, then the real run, which finished with "Deployment successful". The API container reported version 2.1.3 and `/health` returned ok (operator-reported). |
| Backup and rollback evidence | No new backup: the same-day backup `yesterbox-backup-20261115T170847879555Z` and the `rollback-6246772` images from the 2.1.2 deploy were still current, and no data or API change was made. The rollback was not rehearsed. |
| Live check | Operator-reported: signed out, `/?auth_error=gmail_permissions` showed the permission message on the login page and removed the code from the address. This closes the rough edge noted for 2.1.1 (refusal shown as raw JSON). |

Not done for 2.1.0 to 2.1.3: a rehearsed rollback, an independent full restore, a load or penetration test, and verification of the Gmail scopes with Google (the app is in Testing mode with four listed test users).
