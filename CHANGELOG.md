# Changelog

## Unreleased

### Added

- **Hold a meeting time on your calendar.** A reply that states your availability
  now has an **Add hold to calendar** button. It adds a tentative event with no
  guests and updates the reply to say the time is penciled in. This needs a new
  Google permission: add the `calendar.events.owned` scope to the OAuth consent
  configuration, then sign in again.
- **Replies state your availability from Google Calendar.** When an email asks
  for a date or time to meet, the generated reply confirms or declines the times
  offered, or suggests free ones. Calendar data is not sent to OpenAI. If the
  calendar cannot be read, the reply keeps its placeholder and the page says why.

### Changed

- **The inbox shows every message, not just the last few days.** It lists 25
  messages per page, newest first, with Newer and Older buttons, and the counts
  now cover the whole inbox. Search and filters apply to the current page. The
  list asks Gmail for message headers only, never bodies.
- **Assessments cover today and the previous 7 days**, up from 3. Each run can
  include more emails, so it may use more of a user's AI quota. Older messages
  appear in the inbox without a priority.
- **Production images are built by GitHub Actions, not on the server.** CI
  pushes them to GitHub Container Registry once a commit on `main` passes, and
  `deploy/deploy-production.sh` pulls the ones for the commit it deploys.

### Fixed

- **Assessing a busy inbox no longer fails with "Google denied access".** Gmail
  limits how fast messages can be read and reports it as a refusal. Messages are
  now read at a pace within that limit, and a rate-limited assessment is retried.
- **A missing Gmail permission has its own message**, which says how to fix it.
- **Browsers check for a new version after a deploy.** The page was sent without
  caching instructions, so an old copy could stay in use.

## 2.1.3 — make the sign-in message easy to see

### Fixed

- **The sign-in error is now a visible notice above the "Continue with Google"
  button.** In 2.1.2 it appeared below the button in the same grey as the body
  text, where it was easy to miss or fall below the fold on a short window.

## 2.1.2 — friendlier errors and a tidier layout

### Changed

- **Sign-in problems are explained on the login page.** A refused or failed
  Google sign-in now redirects back to the front page with a fixed error code,
  and the page shows a plain message instead of raw JSON. Only known codes are
  understood; nothing from Google or the address is ever displayed.
- **A server that cannot be reached shows plain wording** and a "Try again"
  button instead of the raw `Failed to fetch` text.
- **Long durations on the Metrics page are readable** (`2h 21m`, not `8486.5s`).
- **`legacy/` holds the single-user code.** `gmail_auth.py` (desktop OAuth, the
  fallback for the API-key routes) and `check_for_sending_code.py` (the no-send
  guard) moved there. Production code is unchanged. Run the guard as
  `python legacy/check_for_sending_code.py`.
- Removed a stale "not launch-approved" comment from the production compose file.

## 2.1.1 — sign-in and dependency fixes (deployed 2026-11-14)

### Fixed

- **Unticking a Google permission no longer crashes sign-in.** Google lets users
  untick individual permissions on the consent screen, and the OAuth library
  raises an error when fewer scopes come back than were requested. The callback
  did not catch it, so the user would have seen a server error. Calendar is now
  optional: without it, sign-in works and only the availability check asks the
  user to allow it. Without Gmail read or compose access, sign-in is refused
  with a message that says what to allow. Failed token exchanges now return a
  clear 400, or a 502 when Google cannot be reached, without echoing provider
  text.

### Security

- **`cryptography` upgraded from 47.0.0 to 50.0.2.** `pip-audit` reported seven
  advisories against 47.0.0 and no fixed release was installable because
  `requirements-auth.txt` capped the package below 48. The cap is now
  `>=50,<51`. Both lock files are regenerated; nothing else changed version.
  The package encrypts stored Google tokens. A token encrypted under 47.0.0
  decrypts under 50.0.2, so existing connections keep working.

## 2.1.0 — review fixes (deployed 2026-11-14)

Changes made after an engineering review of 2.0.0. Release 2.0.0 itself is
described in `Yesterbox_2.0_Release_Notes.md`. Deployed to production on
2026-11-14 from tag `v2.1.0`; see the release record in
`docs/RELEASE_CHECKLIST.md`.

### Fixed

- **Budget failures are reported.** An exhausted AI budget used to produce a job
  that "completed" with 0 messages assessed. It now fails with a specific code
  that the UI explains.
- **A rejected Gmail draft save no longer locks the thread.** A definite Gmail
  rejection (400/401/403/404/413/429) releases the duplicate-protection
  reservation. A thread stuck in an uncertain state can be unlocked after
  checking Gmail (`POST /api/v2/drafts/resolve`).
- **Long messages are flagged.** Bodies over 25,000 characters are truncated for
  assessment and marked in the UI instead of being silently cut.
- **Reply drafts survive placeholder formatting slips.** A model reply whose
  placeholder broke the `[UPPER CASE]` format failed the whole preview. The
  format is now repaired before validation, and rejected replies are logged by
  field and error type, never by content.
- **OAuth redirect misconfiguration is caught early.** Preflight and the
  callback check that the redirect host matches the configured domain.
- Smaller fixes: duplicate functions, dead code, stale docstrings, a UI status
  that could never occur.

### Changed

- **Model:** `gpt-4o-mini` replaced by `gpt-6-luna`, chosen with one setting
  (`YESTERBOX_MODEL`). Request parameters adapt to the model family;
  `tools/model_smoke_test.py` checks a live key.
- **Assessment cache is per account**, stored with the job data, included in
  account export and cleared on disconnect. The shared legacy cache is no longer
  used in multi-user mode.
- **Deploy script** stops the worker during a deploy, restarts it after the API
  is healthy, and says so loudly if it could not.
- **Dependencies are locked** (`requirements.lock`, `requirements-ci.lock`); CI
  installs from the lockfile and runs Ruff, ESLint and Prettier.
- Tests no longer touch a developer's real `.yesterbox_cache`.

### Removed

- The legacy command-line tools and their tests. The web application is the
  only supported interface.
- The unfinished account-deletion feature, its operator tooling, and its
  documentation. Users can disconnect Google and export their data; removing
  remaining records is a manual operator task.
- Stray scratch scripts and build artefacts.

### Added

- Reply-pipeline evaluation (`evaluation/reply_eval.py`, 16 synthetic cases,
  spending cap) and recorded results in `docs/EVALUATION.md`.
- MIT licence.
