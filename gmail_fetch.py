
import base64
import binascii
import time as clock
from datetime import datetime, timedelta, time
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

import pandas as pd
from googleapiclient.errors import HttpError

from legacy.gmail_auth import get_gmail_service

# Gmail allows each user 6,000 quota units a minute, and reading a full message
# costs 60: about 100 messages a minute. Reading faster fails with a 403. After
# a short burst, read at most 67 a minute, which leaves room for the web app.
UNPACED_MESSAGES = 20
SECONDS_PER_MESSAGE = 0.9
TZ = ZoneInfo("America/Chicago")
# fetch_emails (used by assessments) covers today plus this many previous days.
ASSESSMENT_DAYS = 7


class HTMLToText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def get_text(self):
        return " ".join(self.parts)


def extract_body(email):
    part = email.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""

    content = part.get_content()
    if part.get_content_type() == "text/html":
        parser = HTMLToText()
        parser.feed(content)
        return parser.get_text()

    return content


def get_date_bounds(now=None):
    """Return timezone-aware [start, end) calendar-day boundaries."""
    today = (now or datetime.now(TZ)).astimezone(TZ).date()
    start = datetime.combine(today - timedelta(days=ASSESSMENT_DAYS), time.min, tzinfo=TZ)
    end = datetime.combine(today + timedelta(days=1), time.min, tzinfo=TZ)
    return start, end


def fetch_emails(gmail_service=None):
    """Fetch inbox messages with an explicitly supplied Gmail client."""
    service = gmail_service if gmail_service is not None else get_gmail_service()
    # Compute date bounds per invocation (not at module import).
    start, end = get_date_bounds()
    query = f"after:{int(start.timestamp())} before:{int(end.timestamp())}"
    rows = []
    skipped = []
    page_token = None
    reads, last_read = 0, 0.0

    while True:
        # Retry temporary API problems (such as 429/5xx responses).
        # If listing still fails, STOP rather than silently process
        # an incomplete inbox.
        result = service.users().messages().list(
            userId="me",
            labelIds=["INBOX"],
            q=query,
            maxResults=100,
            pageToken=page_token,
        ).execute(num_retries=3)

        for item in result.get("messages", []):
            message_id = item.get("id")
            if not message_id:
                skipped.append("(missing message ID)")
                print("Warning: Gmail returned an entry without a message ID; skipped.")
                continue

            if reads >= UNPACED_MESSAGES:
                clock.sleep(max(0.0, last_read + SECONDS_PER_MESSAGE - clock.monotonic()))
            reads, last_read = reads + 1, clock.monotonic()
            try:
                msg = service.users().messages().get(
                    userId="me", id=message_id, format="raw"
                ).execute(num_retries=3)
            except HttpError as exc:
                # A message may disappear between listing and retrieval.
                # Other errors (authentication, quota, outage) must STOP
                # the run so the results are not mistaken for a full inbox.
                status = int(exc.resp.status)
                if status in (404, 410):
                    skipped.append(message_id)
                    print(f"Warning: Gmail message {message_id} is unavailable (HTTP {status}); skipped.")
                    continue
                raise

            try:
                raw = base64.urlsafe_b64decode(msg["raw"] + "===")
                email = BytesParser(policy=policy.default).parsebytes(raw)
                received = datetime.fromtimestamp(
                    int(msg["internalDate"]) / 1000, TZ
                )
                rows.append({
                    "email_id": msg["id"],
                    "date_received": received.strftime("%m/%d/%Y"),
                    "sender": str(email.get("From", "")),
                    "subject": str(email.get("Subject", "")),
                    "body": extract_body(email),
                    "main_recipient": str(email.get("To", "")),
                    "gmail_thread_id": msg["threadId"],
                    "rfc822_message_id": str(email.get("Message-ID", "")),
                })
            except (KeyError, TypeError, ValueError, OverflowError,
                    UnicodeError, binascii.Error) as exc:
                skipped.append(message_id)
                print(f"Warning: could not parse Gmail message {message_id} "
                      f"({type(exc).__name__}); skipped.")

        page_token = result.get("nextPageToken")
        if not page_token:
            break

    if skipped:
        print(f"\nWARNING: {len(skipped)} Gmail message(s) skipped. "
              "Results are incomplete.")

    if not rows:
        print("No usable inbox emails found for the selected dates.")
        return pd.DataFrame()

    return pd.DataFrame(rows).set_index("email_id")


LISTING_HEADERS = ["From", "Subject", "To", "Message-ID"]
INBOX_PAGE_SIZE = 25


def fetch_inbox_listing(gmail_service, page_token=None, page_size=INBOX_PAGE_SIZE):
    """Return one page of inbox message metadata, newest first, with no date limit.

    For the inbox view only. Returns (frame, next_page_token, total): pass
    next_page_token back to get the following page; it is None on the last
    page. total is the number of messages in the inbox.

    It requests format="metadata", so Gmail sends headers but no bodies or
    attachments, and the frame has no "body" column. Assessments keep using
    fetch_emails and its date window.
    """
    service = gmail_service
    messages = service.users().messages()
    rows = []
    skipped = 0

    result = messages.list(
        userId="me",
        labelIds=["INBOX"],
        maxResults=page_size,
        pageToken=page_token,
    ).execute(num_retries=3)

    for item in result.get("messages", []):
        message_id = item.get("id")
        if not message_id:
            skipped += 1
            continue
        try:
            msg = messages.get(
                userId="me", id=message_id, format="metadata",
                metadataHeaders=LISTING_HEADERS,
            ).execute(num_retries=3)
        except HttpError as exc:
            if int(exc.resp.status) in (404, 410):
                skipped += 1
                continue
            raise

        try:
            headers = {
                h.get("name", "").lower(): h.get("value", "")
                for h in msg.get("payload", {}).get("headers", [])
            }
            received = datetime.fromtimestamp(int(msg["internalDate"]) / 1000, TZ)
            rows.append({
                "email_id": msg["id"],
                "date_received": received.strftime("%m/%d/%Y"),
                "sender": headers.get("from", ""),
                "subject": headers.get("subject", ""),
                "main_recipient": headers.get("to", ""),
                "gmail_thread_id": msg["threadId"],
                "rfc822_message_id": headers.get("message-id", ""),
            })
        except (KeyError, TypeError, ValueError, OverflowError):
            skipped += 1

    if skipped:
        print(f"WARNING: {skipped} Gmail message(s) skipped from the inbox listing.")

    label = service.users().labels().get(userId="me", id="INBOX").execute(num_retries=3)
    total = int(label.get("messagesTotal", 0))
    frame = pd.DataFrame(rows).set_index("email_id") if rows else pd.DataFrame()
    return frame, result.get("nextPageToken") or None, total


if __name__ == "__main__":
    df = fetch_emails()

    today = datetime.now(TZ).date()
    print(f"\nDate range: {today - timedelta(days=ASSESSMENT_DAYS)} through {today}")
    print(f"Total emails retrieved: {len(df)}")

    if not df.empty:
        print("\nDataFrame columns:")
        print(df.columns.tolist())

        print("\nFirst 5 emails:")
        print(
            df[["date_received", "sender", "subject"]]
            .head(5)
            .to_string()
        )
