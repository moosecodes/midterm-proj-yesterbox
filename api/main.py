"""Yesterbox API with authenticated inbox assessment and human-approved Gmail drafts.

Email sending is never performed by this API.
"""

import os
import secrets
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field

app = FastAPI(title="Yesterbox API", version="2.1.3")

from api.security_controls import install_security_controls

install_security_controls(app)

from api.operations import install_operations

install_operations(app)
class InboxItem(BaseModel):
    message_id: str
    date_received: str
    sender: str
    subject: str


class InboxResponse(BaseModel):
    account: str
    # Messages on this page (at most 25).
    count: int = Field(ge=0)
    messages: list[InboxItem]
    # Messages in the whole inbox.
    total: int = Field(ge=0)
    # Pass as page_token for the next page; None on the last page.
    next_page_token: str | None = None


# Gmail page tokens are opaque; accept only a short, plain token.
PageToken = Annotated[str | None, Query(max_length=256, pattern=r"^[A-Za-z0-9_-]+$")]


def require_api_key(x_api_key: Annotated[str | None, Header()] = None) -> None:
    """Fail closed if no local development API key has been configured."""
    if os.getenv("YESTERBOX_MULTIUSER") == "1":
        raise HTTPException(status_code=403, detail="Legacy API disabled in multi-user mode")
    expected = os.getenv("YESTERBOX_API_KEY")
    if not expected:
        raise HTTPException(status_code=503, detail="API access not configured")
    if not x_api_key or not secrets.compare_digest(x_api_key, expected):
        raise HTTPException(status_code=401, detail="Unauthorized")


def gmail_client():
    """Never launch desktop OAuth during a web request."""
    from legacy.gmail_auth import get_gmail_service
    try:
        return get_gmail_service(interactive=False)
    except (RuntimeError, FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="Gmail authorization unavailable") from exc


def inbox_reader(service):
    """Keep existing Gmail parsing in one place; accept injected client."""
    from gmail_fetch import fetch_emails
    return fetch_emails(gmail_service=service)


def inbox_listing(service, page_token=None):
    """One page of 25 inbox messages' metadata, with no date limit, for the inbox view."""
    from gmail_fetch import fetch_inbox_listing
    return fetch_inbox_listing(service, page_token=page_token)


@app.get("/health")
def health():
    return {"status": "ok", "service": "yesterbox-api"}


@app.get("/api/v1/inbox", response_model=InboxResponse, dependencies=[Depends(require_api_key)])
def inbox(page_token: PageToken = None, service=Depends(gmail_client)):
    """Return only minimal inbox metadata; never expose message bodies."""
    from legacy.gmail_auth import get_gmail_profile

    try:
        account = get_gmail_profile(service)["emailAddress"]
        df, next_page_token, total = inbox_listing(service, page_token)
        messages = [
            InboxItem(
                message_id=str(message_id),
                date_received=str(row["date_received"]),
                sender=str(row["sender"]),
                subject=str(row["subject"]),
            )
            for message_id, row in df.iterrows()
        ]
    except HTTPException:
        raise
    except Exception as exc:
        # Do not return email contents, access tokens or upstream error details.
        raise HTTPException(status_code=502, detail="Unable to retrieve inbox") from exc
    return InboxResponse(account=account, count=len(messages), messages=messages,
                         total=total, next_page_token=next_page_token)

class AssessmentItem(BaseModel):
    message_id: str
    category: str
    priority: str
    needs_reply: bool
    summary: str
    recommended_action: str
    deadline: str | None = None
    # True when the email was longer than the assessor reads, so this
    # assessment is based on the beginning of the message only.
    body_truncated: bool = False


def build_assessment_item(frame, message_id, assessment) -> "AssessmentItem":
    """Validate one model result and attach facts the model does not decide."""
    from email_assessment import validate_assessment
    from yesterbox_ai import body_exceeds_assessment_limit

    validated = validate_assessment(assessment)
    try:
        truncated = bool(body_exceeds_assessment_limit(frame.loc[message_id]))
    except (KeyError, TypeError, ValueError):
        truncated = False
    return AssessmentItem(message_id=str(message_id), body_truncated=truncated, **validated)


class AssessmentError(BaseModel):
    message_id: str
    code: str = "assessment_unavailable"


class AssessmentResponse(BaseModel):
    account: str
    count: int = Field(ge=0)
    assessed: int = Field(ge=0)
    failed: int = Field(ge=0)
    assessments: list[AssessmentItem]
    errors: list[AssessmentError]


def assessment_reader(service, owner_id=None):
    """Run existing validated assessment/cache pipeline with this account's identity.

    owner_id (the authenticated internal account ID) enables that account's
    own assessment cache in multi-user mode.

    Never drafts or sends. API response excludes email bodies and raw exceptions.
    """
    from legacy.gmail_auth import get_gmail_profile
    from inbox_assessment import assess_inbox

    account = get_gmail_profile(service)["emailAddress"]
    frame = inbox_reader(service)
    results = assess_inbox(frame, mailbox_email=account, owner_id=owner_id)
    return account, frame, results


@app.get(
    "/api/v1/inbox/assessments",
    response_model=AssessmentResponse,
    dependencies=[Depends(require_api_key)],
)
def inbox_assessments(service=Depends(gmail_client)):
    """Read-only email triage. May incur LLM API charges on cache misses."""
    try:
        account, frame, raw_results = assessment_reader(service)
        successful = []
        failures = []
        for message_id in frame.index:
            ident = str(message_id)
            assessment = raw_results.get(message_id)
            if assessment is None:
                failures.append(AssessmentError(message_id=ident))
                continue
            try:
                successful.append(build_assessment_item(frame, message_id, assessment))
            except (ValueError, TypeError):
                failures.append(AssessmentError(message_id=ident))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Unable to assess inbox") from exc

    return AssessmentResponse(
        account=account,
        count=len(frame),
        assessed=len(successful),
        failed=len(failures),
        assessments=successful,
        errors=failures,
    )


# Asynchronous-by-worker workflow. Enqueue is nonblocking and never touches Gmail.
from api.jobs import create_job, get_job, list_jobs


@app.post("/api/v1/jobs/assessments", status_code=202, dependencies=[Depends(require_api_key)])
def enqueue_assessments():
    return create_job()


@app.get("/api/v1/jobs/{job_id}", dependencies=[Depends(require_api_key)])
def job_status(job_id: str):
    job = get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@app.get("/api/v1/jobs", dependencies=[Depends(require_api_key)])
def job_history(limit: int = 25, offset: int = 0):
    """Return metadata only: no assessment bodies or private result payloads."""
    if not 1 <= limit <= 100 or not 0 <= offset <= 10000:
        raise HTTPException(status_code=422, detail="Invalid pagination")
    return {"jobs": list_jobs(limit=limit, offset=offset)}


# Explicit opt-in: protects old shared-key routes from cross-account access.
if os.getenv("YESTERBOX_MULTIUSER") == "1":
    from api.web_auth import install_web_auth
    if not install_web_auth(app):
        raise RuntimeError("Session secret required for multi-user mode")

    from api.tenant import install_tenant_api
    install_tenant_api(app)

    from api.message_detail import install_message_detail
    install_message_detail(app)

    from api.draft_review import install_draft_review
    install_draft_review(app)

    from api.metrics import install_metrics
    install_metrics(app)

    from api.calendar_availability import router as calendar_router
    app.include_router(calendar_router)
    from api.calendar_holds import router as calendar_holds_router
    app.include_router(calendar_holds_router)
