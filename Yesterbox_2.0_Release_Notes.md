# Yesterbox 2.0 — Portfolio Release

A deployed, multi-user AI-powered Gmail review and drafting application that combines structured email assessment with human-controlled reply workflows.

**Live application:** https://yesterbox.moosecodes.net  
**Source:** https://github.com/moosecodes/midterm-proj-yesterbox  
**Release commit:** `891b6d2`

> This file describes release 2.0.0 as deployed at the commit above. Later changes are in [CHANGELOG.md](CHANGELOG.md) and have not been deployed or verified in production.

## Highlights

- Google OAuth sign-in and Gmail inbox retrieval.
- AI-assisted inbox assessment, including urgency, priorities, reply recommendations, and deadlines.
- Structured request extraction and grounded draft generation with validation and bounded correction.
- Persistent, editable working drafts with refresh restoration and regeneration.
- Explicit Gmail draft creation/update, stale-thread safeguards, and duplicate-draft prevention. The application does **not** automatically send messages.
- Background assessment jobs, usage controls, service health monitoring, and a React/FastAPI interface.
- Docker-based deployment behind Caddy, with encrypted SQLite backups to DigitalOcean Spaces.

## Verification

- Local release gates passed, including **577 Python regression tests and 93 subtests**.
- Seven production Gmail acceptance checks passed, including login, AI assessment, draft generation, autosave, regeneration, and saving Gmail drafts without sending.
- Public `/health` endpoint and frontend HTTP `200` verified on release `891b6d2`.
- Post-deployment encrypted database backup, off-server upload, and download-integrity verification passed.
- No benchmark accuracy was claimed for 2.0.0. Evaluation results for the current source are in `docs/EVALUATION.md`.

## Technology

Python, FastAPI, React, TypeScript, OpenAI API, Google Gmail API, SQLite, Docker, Caddy, DigitalOcean Spaces, pytest, and browser/UI regression testing.

## Release scope and limitations

- This is a portfolio/educational application; AI classifications and drafts require human review.
- Gmail is used for assessment and **draft-only** workflows. No automated sending is included.
- Account deletion is **not available** in this release. Unfinished, disabled deletion code existed in the source at this commit and has since been removed (see the changelog).
- Full independent production disaster-recovery restoration is not claimed; the encrypted backup and remote integrity checks have passed.

For engineering details and demo guidance, see the repository README, `docs/PORTFOLIO_DEMO.md`, and `docs/RELEASE_CHECKLIST.md`.
