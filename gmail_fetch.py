
import base64
import binascii
from datetime import datetime, timedelta, time
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

import pandas as pd
from googleapiclient.errors import HttpError

from gmail_auth import service

# Include today and the previous 3 calendar days
TZ = ZoneInfo("America/Chicago")
today = datetime.now(TZ).date()

start = datetime.combine(
    today - timedelta(days=3), time.min, tzinfo=TZ
)

end = datetime.combine(
    today + timedelta(days=1), time.min, tzinfo=TZ
)

query = f"after:{int(start.timestamp())} before:{int(end.timestamp())}"

#last three days
# # Local date boundaries, excluding today
# TZ = ZoneInfo("America/Chicago")
# today = datetime.now(TZ).date()

# start = datetime.combine(
#     today - timedelta(days=3), time.min, tzinfo=TZ
# )

# end = datetime.combine(today, time.min, tzinfo=TZ)
# # end = datetime.combine(
# #     today + timedelta(days=1), time.min, tzinfo=TZ
# # )

# query = f"after:{int(start.timestamp())} before:{int(end.timestamp())}"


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


def fetch_emails():
    rows = []
    skipped = []
    page_token = None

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


if __name__ == "__main__":
    df = fetch_emails()

    print(f"\nDate range: {start.date()} through "
          f"{end.date() - timedelta(days=1)}")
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
