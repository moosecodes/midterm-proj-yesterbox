# Yesterbox Gmail

**An AI-assisted Gmail inbox triage and draft-review application built with Python, the Gmail API, and OpenAI.**

Yesterbox reads recent inbox messages, categorizes them, identifies possible priorities and dates, suggests replies, and prepares Gmail drafts for **explicit human approval**. It also produces executive and deadline reports and evaluates the quality of proposed replies.

> **Drafts only — never automatic sending.** Yesterbox does not implement a Gmail send operation. The SINGLE and BATCH workflows can create a Gmail draft only after the user confirms the action. The PREVIEW and reporting workflows are read-only with respect to Gmail.

This project extends an original Johns Hopkins Applied Generative AI Yesterbox notebook into a command-line Gmail integration.

## Features

- **Gmail integration:** Fetch messages currently in the Inbox through Google's Gmail API, rather than importing a CSV file.
- **AI triage:** Classify each message into six categories, assign a priority, recommend whether a reply is needed, summarize the content, and identify a possible date.
- **Single-message review:** Browse all fetched emails, select one, review an AI-generated reply when eligible, or write a manual reply.
- **Batch review:** Generate eligible reply proposals and approve, edit, skip, or quit one conversation at a time.
- **Reply evaluation:** Score AI-generated replies for **Relevance, Clarity, Actionability, and Factual Accuracy** (1–5), with explanations and improvement suggestions.
- **Executive report:** Show inbox totals, category and priority breakdowns, and items needing attention.
- **Deadline report:** Review extracted date mentions, possible action deadlines, scheduled events, billing dates, and uncertain ownership.
- **Final briefing:** Combine priorities, reply recommendations, and deduplicated date references into a consolidated review.
- **Assessment caching:** Reuse validated email assessments within the same Chicago calendar day to reduce repeat OpenAI requests.
- **Draft safeguards:** Check reply eligibility, existing Gmail drafts, conversation freshness, and explicit approval before saving.

AI classifications, dates, suggested actions, and quality scores are **advisory**, not independently verified facts.

## Requirements

- Python **3.11 or newer** recommended
- A Google account and a Google Cloud project with the **Gmail API enabled**
- Google OAuth **Desktop app** client credentials
- An OpenAI API key with API access and available credits
- Internet access for Gmail and OpenAI requests

The application currently uses `gpt-4o-mini` for OpenAI requests (configured in `yesterbox_ai.py` and the reply evaluator).

## Quick start

### 1. Install Python packages

Clone your repository and open its directory, then create an environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install \
  pandas openai python-dotenv \
  google-api-python-client google-auth google-auth-oauthlib google-auth-httplib2
```

If you already use a Conda/Mamba environment, activate that environment and run the `pip install` command there instead.

> **Legacy environment file:** `environment.yml` originated from the notebook environment and contains many unrelated, platform-specific package pins. It may require cleanup before it can be used as a reproducible installation method for this Gmail app. The minimal installation above is the recommended starting point.

### 2. Configure Google OAuth

1. Open the [Google Cloud Console](https://console.cloud.google.com/) and create or select a project.
2. Enable the **Gmail API** for that project.
3. Configure the Google Auth Platform / OAuth consent screen. If the app is in **Testing** mode, add the Gmail account you intend to use as a test user.
4. Create an OAuth client of type **Desktop app**.
5. Download its client JSON and save it in the project root as **`credentials.json`**.

Yesterbox requests these Gmail OAuth scopes:

| Scope | Purpose |
| --- | --- |
| `gmail.readonly` | Retrieve and inspect messages and conversation details |
| `gmail.compose` | Create and inspect Gmail drafts |

**Important:** Google's `gmail.compose` permission is broader than draft creation and can also authorize sending through the API. Yesterbox's code deliberately uses **draft creation only**; OAuth scopes alone do not enforce its no-send policy. Review the code and permissions before authorizing a real mailbox.

On first launch, Google opens a browser for authorization. After approval, the application saves a local `token.json` for future access. Keep both JSON files private.

### 3. Configure OpenAI

Create a `.env` file in the project root:

```dotenv
OPENAI_API_KEY=your_openai_api_key_here
```

Do **not** commit this file. OpenAI API usage may incur charges. If you created a `.venv/` directory inside the repository, add `.venv/` to `.gitignore` before staging changes; the existing project ignore file may not cover it.

### 4. Run Yesterbox

```bash
python yesterbox.py
```

Choose one of the interactive workflows, or run a specific mode directly:

```bash
python yesterbox.py --mode single
python yesterbox.py --mode batch
python yesterbox.py --mode preview
python yesterbox.py --mode executive
python yesterbox.py --mode deadline
python yesterbox.py --mode final
```

## Workflows

| Mode | Description | Gmail writes |
| --- | --- | --- |
| `single` | Review a selected email; generate or manually write a reply; approve saving | **Draft only**, on confirmation |
| `batch` | Review AI-generated proposals with evaluation scores and SAVE / EDIT / SKIP / QUIT | **Draft only**, on confirmation |
| `preview` | Preview eligible reply proposals | None |
| `executive` | Summarize the inbox, priorities, and AI-recommended actions | None |
| `deadline` | Analyze extracted dates, event types, and likely action owners | None |
| `final` | Produce a consolidated summary and recommendations | None |

In SINGLE mode, an AI reply is offered only when a message passes the eligibility checks. You can also choose **MANUAL** for other emails, subject to Gmail thread-safety checks. Saving an AI reply requires typing `CREATE`; manually written replies use `SAVE`. Batch saving also requires a separate explicit confirmation.

### Standalone commands

```bash
# Try the four-criterion AI evaluator using fictional example text
python yesterbox_reply_evaluation.py --demo

# Executive report without its additional AI-written insights
python yesterbox_executive_report.py --no-ai-insights

# Final briefing without its optional AI-written narrative
python yesterbox_final_report.py --no-ai-narrative
```

## How messages are selected

`gmail_fetch.py` queries the **Inbox** for **today and the previous three calendar days**, using the `America/Chicago` timezone. This is a four-calendar-day inclusive window, **not** a rolling 72-hour window. The script processes all matching pages of results and extracts the message's sender, recipient, subject, text body, receipt date, and Gmail message/thread identifiers.

The original message is used as context for classification and response drafting. Attachments and other external materials are **not independently verified** merely because an email mentions them.

## Local assessment cache

The first assessment of an email typically calls OpenAI. Subsequent runs on the same local day can reuse validated results:

```text
[1/8] [OpenAI] Example subject
Assessment cache: 0 reused, 8 assessed live.

# Second run, assuming no relevant messages changed:
[1/8] [cached] Example subject
Assessment cache: 8 reused, 0 assessed live.
```

The cache uses SQLite at:

```text
.yesterbox_cache/assessments.sqlite3
```

Its keys include a hash of relevant message content, mailbox, model, date, and a configured prompt-version value. A new Chicago calendar day or a changed message triggers reassessment. **If you change the assessment prompt in a version that uses a manually defined `CACHE_VERSION`, update that value to invalidate the old cache.**

Disable the cache for a run:

```bash
YESTERBOX_DISABLE_CACHE=1 python yesterbox.py --mode executive
```

The cache does **not** store the full original email body, but it stores AI-generated summaries and recommendations that may still contain sensitive information. Keep this database private. Report narratives and draft generation may make separate OpenAI requests even when assessments are cached.

## Safety and privacy

- **No sending endpoint:** The application creates drafts using Gmail's `users.drafts.create` API; it does not call the Gmail send API.
- **Explicit human confirmation:** A preview or AI score cannot create a draft automatically.
- **Reply safeguards:** Existing drafts, changed conversation state, and recipient/thread suitability are checked before draft creation.
- **Untrusted input:** Email bodies may contain misleading or malicious instructions; AI output and message-derived facts require review.
- **Personal information:** Message bodies and related metadata are provided to the OpenAI API for classification, drafting, and evaluation. Consider this before using Yesterbox with confidential or regulated correspondence.
- **Private files:** Never commit `.env`, `credentials.json`, `token.json`, `.yesterbox_cache/`, or a local `.venv/`. Audit notebooks, CSV datasets, logs, and backups for private email content before uploading them to a public repository.

Yesterbox is a personal productivity and educational project, not an automated decision-maker. Do not rely on it alone for security alerts, financial deadlines, medical matters, or other high-stakes decisions.

## Testing

Run the offline regression suite:

```bash
python -m unittest discover -s tests -p "test_*.py" -v
```

The suite exercises assessment validation, report generation, date interpretation, caching, reply evaluation, and draft approval/safety logic using mocked services. **Passing offline tests does not replace a live Gmail verification.**

There is also a basic static scan of selected core modules for direct email-sending calls:

```bash
python check_for_sending_code.py
```

This scan is a supplemental check, not a comprehensive security audit.

## Project layout

```text
.
├── yesterbox.py                    # Interactive launcher and --mode CLI
├── gmail_auth.py                   # Google OAuth credentials and Gmail client
├── gmail_fetch.py                  # Gmail Inbox retrieval and MIME parsing
├── gmail_drafts.py                 # Single-email review, assessment, draft creation
├── email_assessment.py            # AI classification and structured validation
├── assessment_cache.py            # Local SQLite assessment cache
├── yesterbox_ai.py                 # OpenAI configuration and shared prompts
├── yesterbox_batch_review.py      # Interactive batch review and draft approval
├── yesterbox_batch_preview.py     # Read-only reply previews
├── yesterbox_reply_evaluation.py  # LLM-as-a-Judge reply scoring
├── yesterbox_executive_report.py  # Executive inbox report
├── yesterbox_deadline_report.py   # Date and deadline review
├── yesterbox_final_report.py      # Consolidated final briefing
├── check_for_sending_code.py      # Supplemental static send-call scan
├── tests/                          # Offline regression tests
├── yesterbox_dev.ipynb            # Original notebook-based project
├── .env                            # Local OpenAI API key (do not commit)
├── credentials.json                # Google OAuth client secrets (do not commit)
├── token.json                      # Google OAuth tokens (do not commit)
└── .yesterbox_cache/               # Private local cache (do not commit)
```

## Troubleshooting

| Problem | Check |
| --- | --- |
| `credentials.json` missing | Download a **Desktop app** OAuth client JSON and place it in the project root. |
| Google authorization blocked | Confirm the Gmail API, OAuth consent configuration, scopes, and test-user access. |
| OAuth scope changes | Remove the local `token.json` and complete the authorization flow again. Do not commit the old token. |
| `OPENAI_API_KEY` missing | Add the key to `.env` in the project root. |
| No emails found | Confirm messages are in the Inbox and fall within the Chicago four-calendar-day window. |
| AI suggests replies but none are eligible | Check for existing drafts, forwards, messages not addressed to you, or stale conversations. |
| Evaluation gives a questionable score | Treat it as advisory and compare the proposed reply with the original email. |
| Cached assessment appears stale | Run with `YESTERBOX_DISABLE_CACHE=1`, or remove the private cache directory while Yesterbox is not running. |
| Dependency conflicts from `environment.yml` | Use a fresh Python virtual environment and the minimal package installation above. |

## Development status

The Gmail integration, single and batch draft review, reports, four-criterion evaluation, and same-day assessment cache have been exercised through the project's offline tests and interactive Gmail workflows. Additional improvements are in progress, especially around factual grounding, accurate assignment of action ownership, and more reproducible dependency management.

**No automatic email sending is implemented.**
