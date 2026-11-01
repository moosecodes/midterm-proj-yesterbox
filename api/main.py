"""Local-development read-only API; no Gmail drafts or send operations."""

import os
import secrets
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

app = FastAPI(title="Yesterbox API", version="0.1.0")


class InboxItem(BaseModel):
    message_id: str
    date_received: str
    sender: str
    subject: str


class InboxResponse(BaseModel):
    account: str
    count: int = Field(ge=0)
    messages: list[InboxItem]


def require_api_key(x_api_key: Annotated[str | None, Header()] = None) -> None:
    """Fail closed if no local development API key has been configured."""
    expected = os.getenv("YESTERBOX_API_KEY")
    if not expected:
        raise HTTPException(status_code=503, detail="API access not configured")
    if not x_api_key or not secrets.compare_digest(x_api_key, expected):
        raise HTTPException(status_code=401, detail="Unauthorized")


def gmail_client():
    """Never launch desktop OAuth during a web request."""
    from gmail_auth import get_gmail_service
    try:
        return get_gmail_service(interactive=False)
    except (RuntimeError, FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="Gmail authorization unavailable") from exc


def inbox_reader(service):
    """Keep existing Gmail parsing in one place; accept injected client."""
    from gmail_fetch import fetch_emails
    return fetch_emails(gmail_service=service)


@app.get("/health")
def health():
    return {"status": "ok", "service": "yesterbox-api"}


@app.get("/api/v1/inbox", response_model=InboxResponse, dependencies=[Depends(require_api_key)])
def inbox(service=Depends(gmail_client)):
    """Return only minimal inbox metadata; never expose message bodies."""
    from gmail_auth import get_gmail_profile

    try:
        account = get_gmail_profile(service)["emailAddress"]
        df = inbox_reader(service)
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
    return InboxResponse(account=account, count=len(messages), messages=messages)
