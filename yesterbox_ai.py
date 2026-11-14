
import os
from pathlib import Path

from dotenv import load_dotenv
from openai import APIConnectionError, APIStatusError, OpenAI, RateLimitError
from yesterbox_model import configured_model

load_dotenv(Path(__file__).with_name(".env"))

if not os.getenv("OPENAI_API_KEY"):
    raise RuntimeError("Set OPENAI_API_KEY in your .env file.")

# A bounded timeout and SDK retries apply to both the AI assessor and draft generator.
client = OpenAI(timeout=45.0, max_retries=2)
# Change the model with YESTERBOX_MODEL (see yesterbox_model.py).
MODEL = configured_model()

# Original Yesterbox classification categories
CATEGORIES = [
    "Urgent & High-Priority Emails",
    "Deadline-Driven Emails",
    "Routine Updates & Check-ins",
    "Non-Urgent Informational Emails",
    "Personal & Social Emails",
    "Spam/Unimportant Emails",
]

CRITICAL = set(CATEGORIES[:2])


def ask_ai(system_prompt, email_text):
    """Request a response; fail safely when OpenAI is unavailable or empty."""
    try:
        from api.quota import completion
        response = completion(
            client, model=MODEL, max_tokens=1000, temperature=0,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": email_text},
            ],
        )
    except RateLimitError as exc:
        raise RuntimeError(
            "OpenAI rate limit or quota reached; request not completed."
        ) from exc
    except APIConnectionError as exc:
        raise RuntimeError(
            "OpenAI connection/timeout failed after configured retries."
        ) from exc
    except APIStatusError as exc:
        raise RuntimeError(
            f"OpenAI request failed (HTTP {exc.status_code})."
        ) from exc


    if not response.choices or not response.choices[0].message.content:
        raise ValueError("OpenAI returned no response text.")
    content = response.choices[0].message.content.strip()
    if not content:
        raise ValueError("OpenAI returned an empty response.")
    return content


# Longest email body the assessor reads. Kept equal to the reply pipeline's
# limit (api.message_detail._MAX_BODY_CHARS) so both features see the same text.
ASSESSMENT_BODY_LIMIT = 25_000


def body_exceeds_assessment_limit(row) -> bool:
    """True when the assessor could only be shown the start of this email."""
    return len(str(row["body"])) > ASSESSMENT_BODY_LIMIT


def email_context(row):
    body = str(row["body"])
    context = (
        f"From: {row['sender']}\n"
        f"Received: {row['date_received']}\n"
        f"Subject: {row['subject']}\n"
        f"Body:\n{body[:ASSESSMENT_BODY_LIMIT]}"
    )
    if len(body) > ASSESSMENT_BODY_LIMIT:
        # Tell the model, so it does not present a partial reading as complete.
        context += (
            f"\n\n[Yesterbox note: this email is longer than the "
            f"{ASSESSMENT_BODY_LIMIT:,} characters shown above. Assess only what is shown.]"
        )
    return context
