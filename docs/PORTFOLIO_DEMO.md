# Yesterbox — five-minute employer demo

Use a **separate fictional/test Gmail mailbox**; redact identifying details and never display OAuth credentials, live API keys, or private checkpoint files. This is a plan for screenshots/video, not a claim that a live walkthrough has been recorded.

## Suggested walkthrough

1. **00:00–00:30 — Problem and product.** Explain inbox overload and the human-in-the-loop safety boundary: assessment and drafts only, no sends.
2. **00:30–01:15 — Inbox and priorities.** Sign in to the test mailbox and show classifications, a deadline, and recommended actions from a completed assessment.
3. **01:15–02:30 — AI robustness.** Open a multi-request test email; show grounded request extraction, a generated preview, and explain validation and bounded corrective retry.
4. **02:30–03:30 — Persistent working draft.** Edit, reload, regenerate, and demonstrate that saving updates the same Gmail draft ID rather than creating duplicates.
5. **03:30–04:15 — Operations.** Show job progress, worker reliability metrics, usage/cost estimates, and account-scoped behavior.
6. **04:15–05:00 — Engineering story.** Show the architecture diagram, automated tests, Docker deployment design, the evaluation results in `docs/EVALUATION.md`, and the backup and restore tooling.

## Screenshots to capture (after verification)

- Login or overview (with fictional data) — `docs/screenshots/overview.png`
- Inbox with AI categories / priority
- Draft queue, source email and draft preview — `docs/screenshots/review-queue.png`
- Edited draft / Gmail draft saved state
- Metrics dashboard and jobs list — `docs/screenshots/metrics.png`
- CI checks and architecture diagram

Place sanitized images in `docs/screenshots/` only after reviewing them for personal data. Update the README with links to **real captured media** rather than invented screenshots.

## Credible engineering discussion

- Explain why the app uses an explicit Gmail draft-only boundary despite the broad OAuth compose scope.
- Describe isolation by authenticated internal user ID, local working-reply revisions, duplicate-save protections, and stale thread checks.
- Walk through a structured response failure and show how the validation layer prevents unsupported claims from becoming a saved draft.
- Distinguish mocked regression tests, synthetic evaluation input, real model benchmark results, and a verified production deployment.
- Be transparent that there is no in-app account deletion: users can disconnect Google and export their data.
