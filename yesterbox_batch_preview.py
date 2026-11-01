"""Yesterbox Phase 2, Step 1: preview proposed replies for every eligible thread.

Read-only with respect to Gmail: this program makes Gmail read requests and
OpenAI calls, but does NOT create, update, or send Gmail messages or drafts.
It reuses the Phase 1 assessment and recipient/thread safeguards in
``gmail_drafts.py``.
"""

from gmail_auth import get_gmail_service
from gmail_fetch import fetch_emails
from gmail_drafts import assess_inbox, find_candidates, generate_reply


def main(gmail_service=None):
    service = gmail_service if gmail_service is not None else get_gmail_service()
    my_email = service.users().getProfile(
        userId="me"
    ).execute()["emailAddress"].lower()

    df = fetch_emails(gmail_service=service)
    if df.empty:
        print("No inbox emails found for the configured date range.")
        print("No Gmail drafts created or sent.")
        return

    # Assess every retrieved message independently of priority.
    assessments = assess_inbox(df, mailbox_email=my_email)
    candidates = find_candidates(df, my_email, assessments, gmail_service=service)
    suggested_count = sum(
        assessment["needs_reply"] for assessment in assessments.values()
    )

    print("\n=== BATCH DRAFT REVIEW ===")
    print(f"Emails retrieved:                {len(df)}")
    print(f"Emails successfully assessed:    {len(assessments)}")
    print(f"AI says a reply is appropriate:  {suggested_count}")
    print(f"Eligible reply conversations:    {len(candidates)}")
    print("\nOnly eligible conversations get proposed drafts.")
    print("Messages excluded by Gmail safeguards are not drafted.")

    generated = 0
    declined = 0
    failed = 0

    for i, candidate in enumerate(candidates, start=1):
        assessment = candidate["assessment"]
        print(f"\n{'=' * 72}")
        print(f"PROPOSAL #{i} OF {len(candidates)}")
        print(f"Subject: {candidate['subject']}")
        print(f"To: {candidate['reply_to']}")
        print(f"Category: {assessment['category']}")
        print(f"Priority: {assessment['priority']}")
        print(f"Summary: {assessment['summary']}")
        print(f"Recommended action: {assessment['recommended_action']}")
        print("-" * 72)

        try:
            reply = generate_reply(candidate)
        except Exception as exc:
            failed += 1
            print(f"Draft generation failed ({type(exc).__name__}): {exc}")
            continue

        if not reply or reply.strip() == "NO_REPLY":
            declined += 1
            print("No suitable AI reply generated; review this email manually.")
            continue

        generated += 1
        print("PROPOSED REPLY (not saved):")
        print(reply)

    print(f"\n{'=' * 72}")
    print("=== REVIEW RESULTS ===")
    print(f"Drafts previewed:       {generated}")
    print(f"AI declined:           {declined}")
    print(f"Generation errors:     {failed}")
    print("Gmail drafts created:  0")
    print("Gmail emails sent:     0")
    print("\nPREVIEW ONLY. No drafts were created or sent.")
    print("Use gmail_drafts.py for a single, explicitly approved Gmail draft.")


if __name__ == "__main__":
    main()
