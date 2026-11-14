# Yesterbox 2.0 — AI-assisted Gmail review

**A full-stack, human-in-the-loop AI assistant built with React, FastAPI, Python, and the Gmail API.**

[Live application](https://yesterbox.moosecodes.net) · [Release checklist](docs/RELEASE_CHECKLIST.md) · [Demo script](docs/PORTFOLIO_DEMO.md)

Yesterbox helps users review recent Gmail, prioritize messages, extract requests and deadlines, and prepare editable reply drafts. **It never sends email automatically.** A user must explicitly review and save a Gmail *draft*; creating a Gmail draft is not sending a message.

> **Release scope:** Google login, inbox review, AI assessments, editable working replies, explicit Gmail draft save/update, job history, account metrics, Google disconnect and account-data export are implemented in this source branch. The checkpoint-gated account-deletion backend is **disabled by default** and requires separate operator approval and production validation; do not advertise live account deletion until that rollout is complete. A source feature is not proof that it has been deployed to the live site.

## Product tour

1. **Sign in with Google.** OAuth login creates a tenant-scoped session and connects Gmail read/compose access.
2. **Review your inbox.** Inspect recent messages, subjects, sender details, and source text.
3. **Run an AI assessment.** A background worker classifies importance, summarizes messages, and surfaces suggested actions and dates.
4. **Open the draft queue.** Select a message, inspect the original context, and generate a proposed response.
5. **Edit before saving.** A local working draft persists with revision checks; regeneration replaces the working proposal.
6. **Save intentionally.** Yesterbox creates or updates a Gmail draft after confirmation. It never sends it.
7. **Inspect reliability.** Assessment job status, failure codes, usage, estimated costs, and performance metrics are available in the app.

### Screenshots and demo

See [docs/PORTFOLIO_DEMO.md](docs/PORTFOLIO_DEMO.md) for a reproducible walkthrough and a list of screenshots to capture from a **fictional/test mailbox**. Real inbox contents, OAuth tokens, and account identifiers should not appear in a public demo.

## Architecture

```mermaid
flowchart LR
  Browser[React / TypeScript] -->|same-origin auth / API| Edge[Caddy HTTPS]
  Edge --> API[FastAPI multi-user API]
  API --> SQLite[(Account-owned SQLite stores)]
  API --> Gmail[Gmail API: read / compose drafts]
  API --> Jobs[Job queue]
  Jobs --> Worker[Background assessment worker]
  Worker --> AI[OpenAI assessment pipeline]
  Worker --> SQLite
  API --> Validator[Request extraction + semantic validation]
  Validator --> AI
  API -. operator-gated deletion only .-> Registry[Versioned deletion registry / offline signed checkpoints]
```

| Layer | Main technologies and safeguards |
| --- | --- |
| UI | React 19, TypeScript, Vite, draft queue, editable drafts, metrics |
| API | FastAPI, server-side sessions, OAuth, CSRF checks, account-scoped endpoints |
| AI | Structured assessment, request extraction, reply composer, grounding and quality gates |
| Jobs | SQLite-backed work queue, worker heartbeats, retries, quotas and usage accounting |
| Drafts | Revisioned local working replies, stale-thread checks, duplicate protection, explicit Gmail draft save/update |
| Infrastructure | Docker Compose, unprivileged API/worker containers, Caddy TLS, encrypted remote backups |
| Privacy | Google disconnect, account export, feature-flagged operator-approved deletion and version-aware recovery |

## Google Calendar availability

Draft Queue can check all calendars owned by the signed-in Google account and show free windows for a selected meeting duration. This read-only check uses free/busy data, requires additional Google consent, and does not create events or automatically add times to replies. See [Calendar setup and limitations](docs/GOOGLE_CALENDAR.md).

## AI and product-safety design

- Email bodies are untrusted input. The AI pipeline validates structured output and attempts bounded recovery from malformed responses.
- Suggested replies are advisory and must be checked for unsupported claims, missing requested items, recipients, and stale conversation state.
- Draft creation/update requires explicit approval and includes checks designed to avoid duplicate drafts.
- Gmail OAuth `gmail.compose` is technically broader than draft-only access; the **application** enforces the no-send boundary, not the OAuth scope alone.
- Account deletion is not a normal one-click removal: when enabled, the initial request returns **202 Accepted** and disables access pending independent operator approval. Until that process has been validated operationally, **leave `YESTERBOX_ENABLE_ACCOUNT_DELETION=0`**.
- Prompts and message content may be shared with the OpenAI API. Use a separate demonstration mailbox; do not process regulated or confidential mail without an appropriate review.

## Reproduce the project locally

**Prerequisites:** Python 3.11, Node.js 22, Gmail API OAuth configuration, OpenAI API credentials for paid evaluations and live assessments. Browser and unit tests use mocks and do not require an actual mailbox.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-ci.lock   # pinned runtime, test and lint versions
cd frontend && npm ci && cd ..
```

For interactive use, configure your own Google OAuth **Web application** credentials (`credentials-web.json`) and private environment settings; copy `.env.example` to `.env`, fill it in, and run `python tools/check_local_setup.py`. **Do not commit or share OAuth JSON, API keys, `.env*`, checkpoint private keys, or SQLite databases.** For local development, start FastAPI and a worker using private settings and use `cd frontend && npm run dev` to proxy `/auth` and `/api` to `127.0.0.1:8000`. The legacy CLI (`python yesterbox.py`) requires separate Desktop OAuth configuration; see the source workflows for legacy commands.

## Quality gates

```bash
# Offline Python / security regression suite (needs no credentials or .env)
python3 -m pytest -q

# Lint (correctness rules; configured in pyproject.toml)
ruff check .

# React unit tests, React integration tests and production build
cd frontend
npm run lint
npm run format:check
npm test
npm run test:ui
npm run build
npm run test:e2e  # requires Playwright Chromium installed
cd ..

# Supplemental no-send static check
python3 check_for_sending_code.py

# Check critical release source files in a COMPLETE checkout
python3 -m tools.release_readiness

# Single local verification command (does not deploy)
bash tools/verify_release_candidate.sh

# Production API Docker image and imports (requires Docker)
docker build -f deploy/Dockerfile -t yesterbox-release-check .
docker run --rm --entrypoint python yesterbox-release-check -c "import boto3, tools.deletion_approval, tools.offsite_deletion_registry; print('Imports PASS')"
```

The [CI workflow](.github/workflows/ci.yml) runs Python regressions, React tests and builds, and Docker import checks. The separate [browser workflow](.github/workflows/browser-e2e.yml) runs Playwright. Passing mocked tests **does not** prove real Google/OAuth operation, OpenAI quality, or production disaster recovery.

## Reproducible AI evaluation

The repository includes a small **fictional 12-message gold dataset** in `evaluation/portfolio_synthetic_gold.jsonl`. It is a test input, **not a reported model performance score**. The benchmark CLI defaults to a no-cost dry run:

```bash
python3 -m evaluation.benchmark_phase25 --gold evaluation/portfolio_synthetic_gold.jsonl --max-cases 12
```

To measure actual OpenAI performance, use a private labeled benchmark large enough for the release decision, review model pricing, then explicitly allow paid calls and write outputs to an ignored private directory (using fresh names each run). Example:

```bash
python3 -m evaluation.benchmark_phase25 \
  --gold evaluation/portfolio_synthetic_gold.jsonl \
  --max-cases 12 --allow-paid --max-spend-usd 1 \
  --out .yesterbox_cache/portfolio_predictions.jsonl \
  --report .yesterbox_cache/portfolio_report.json
```

**Do not publish a score until the real model run has completed** and a reviewer has checked factual grounding. The cost envelope in the CLI is an estimate, not a billing guarantee; pricing should be reviewed before use.

## Deployment and honest release status

The live endpoint is `https://yesterbox.moosecodes.net`; this README describes **source capabilities**, not an independently verified live feature inventory. Before claiming full deployment, complete [docs/RELEASE_CHECKLIST.md](docs/RELEASE_CHECKLIST.md): fresh verified backup, Compose validation, test/build gates, database migration and rollback rehearsal, real OAuth/Gmail assessment and drafts-only smoke test, metrics and retention verification, and a tagged GitHub release. Account deletion should remain disabled unless its full operator process is approved.

## Project origins

Yesterbox began as a Johns Hopkins Applied Generative AI coursework project and has evolved into a multi-user AI engineering portfolio application. The separate CLI entrypoints remain for educational and regression purposes; the React/FastAPI service is the primary portfolio presentation.

**Limitations:** AI can make mistakes; draft recommendations are not authoritative. The project is not a substitute for audited enterprise mail handling, legal compliance review, or independent security certification.
