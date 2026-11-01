"""Yesterbox Phase 2, Step 2 — review a batch of AI replies and save drafts.

Gmail write operation: users.drafts.create() via gmail_drafts.save_draft().
This module does not send email. Every draft requires explicit confirmation.

Usage:
    python yesterbox_batch_review.py

Keep gmail_drafts.py, gmail_fetch.py, gmail_auth.py, email_assessment.py,
and yesterbox_ai.py in the same project directory.
"""

from gmail_auth import get_gmail_service
from gmail_fetch import fetch_emails
from gmail_drafts import (
    assess_inbox,
    find_candidates,
    generate_reply,
    get_existing_draft_threads,
    save_draft,
)


def ask(prompt):
    """Read input; Ctrl+C / Ctrl+D cancels the current session safely."""
    try:
        return input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        print("\nSession cancelled. No further drafts will be created.")
        return None


def write_replacement():
    """Write a COMPLETE replacement for the AI reply (not a patch)."""
    print("\n=== REPLACE PROPOSED REPLY ===")
    print("Write your complete revised response below.")
    print("Type END on a line by itself when finished.\n")
    lines = []
    while True:
        try:
            line = input()
        except (EOFError, KeyboardInterrupt):
            print("\nEditing cancelled. Nothing saved.")
            return None
        if line == "END":
            break
        # Preserve indentation and blank lines in the drafted email.
        lines.append(line)

    replacement = "\n".join(lines).strip()
    if not replacement:
        print("Empty replacement: proposal skipped.")
        return None
    return replacement


def still_safe_to_draft(candidate, gmail_service=None):
    """Recheck Gmail just before saving; fail closed on API errors."""
    service = gmail_service if gmail_service is not None else globals().get("service") or get_gmail_service()
    thread_id = candidate["thread_id"]
    if thread_id in get_existing_draft_threads(gmail_service=service):
        print("An existing draft was found in this conversation. Skipping.")
        return False

    thread = service.users().threads().get(
        userId="me", id=thread_id, format="metadata"
    ).execute()
    messages = thread.get("messages", [])
    if not messages:
        print("Conversation is empty or unavailable. Skipping.")
        return False

    newest = max(messages, key=lambda msg: int(msg.get("internalDate", 0)))
    if newest.get("id") != candidate["row"].name:
        print("A newer message exists in this conversation. Skipping stale reply.")
        return False
    return True


def review_proposal(number, total, candidate, reply, my_email, *, evaluator=None, evaluation_printer=None, gmail_service=None):
    """Evaluate and review a proposal. Return 'saved', 'skipped', or 'quit'.

    Evaluation is advisory. Only the subsequent explicit CONFIRM creates a draft.
    Optional injected evaluation functions make this workflow testable offline.
    """
    print(f"\n{'=' * 72}")
    print(f"REVIEW {number} OF {total}")
    print(f"Subject: {candidate['subject']}")
    print(f"To: {candidate['reply_to']}")
    print(f"Priority: {candidate['assessment']['priority']}")
    print(f"Summary: {candidate['assessment']['summary']}")
    print(f"Recommended action: {candidate['assessment']['recommended_action']}")
    print("-" * 72)
    if reply is None:
        print("AI reply not available. You can write a manual replacement or skip.")
    else:
        print("PROPOSED AI REPLY (not yet saved):\n")
        print(reply)

        # Evaluate on review, not on draft creation. A failed evaluation never
        # represents a passing score and never saves a draft automatically.
        row = candidate.get("row")
        original_body = str(row["body"]) if row is not None else ""
        if not original_body.strip():
            print("\nAI evaluation unavailable: original email body is missing.")
        else:
            try:
                if evaluator is None or evaluation_printer is None:
                    from yesterbox_reply_evaluation import (
                        evaluate_reply,
                        print_evaluation,
                    )
                    evaluator = evaluator or evaluate_reply
                    evaluation_printer = evaluation_printer or print_evaluation
                assessment = evaluator(
                    candidate["subject"],
                    original_body,
                    reply,
                    sender=str(row.get("sender", "")),
                    recipient=candidate["reply_to"],
                )
                evaluation_printer(assessment, standalone=False)
            except Exception as exc:
                print(
                    "\nWARNING: AI evaluation unavailable "
                    f"({type(exc).__name__}: {exc})."
                )
                print("Review the original email and proposal manually.")

            # Rule-based, advisory grounding check; never blocks or saves.
            if original_body.strip():
                try:
                    from draft_grounding import report_grounding
                    report_grounding(original_body, reply)
                except Exception as exc:
                    print(f"\nWARNING: grounding check unavailable ({type(exc).__name__}).")

    while True:
        print("\nOptions: SAVE (AI reply), EDIT (write replacement), SKIP, QUIT")
        choice = ask("Choose an action: ")
        if choice is None:
            return "quit"
        choice = choice.upper()

        if choice == "QUIT" or choice == "":
            return "quit"
        if choice == "SKIP":
            print("Skipped. Nothing saved for this conversation.")
            return "skipped"
        if choice == "SAVE":
            if reply is None:
                print("No AI response available. Choose EDIT, SKIP, or QUIT.")
                continue
            final_text = reply
        elif choice == "EDIT":
            final_text = write_replacement()
            if final_text is None:
                print("No replacement accepted. This proposal was skipped.")
                return "skipped"
            print("Note: AI evaluation above applies to the original proposal, not your edit.")
        else:
            print("Unrecognized action. Enter SAVE, EDIT, SKIP, or QUIT.")
            continue

        print("\n=== FINAL GMAIL DRAFT PREVIEW ===")
        print(f"To: {candidate['reply_to']}")
        print(f"Subject: {candidate['subject']}")
        print("\n" + final_text)
        confirmation = ask("\nType CONFIRM to save this Gmail draft, or Enter to skip: ")
        if confirmation is None:
            return "quit"
        if confirmation.upper() != "CONFIRM":
            print("Not confirmed. This proposal was skipped.")
            return "skipped"

        try:
            if not (still_safe_to_draft(candidate, gmail_service=gmail_service) if gmail_service is not None else still_safe_to_draft(candidate)):
                return "skipped"
            result = (save_draft(candidate, final_text, my_email, gmail_service=gmail_service)
                      if gmail_service is not None else save_draft(candidate, final_text, my_email))
        except Exception as exc:
            # The API might have succeeded even if the response was lost.
            # Do NOT retry draft creation automatically.
            print(f"Could not confirm draft creation ({type(exc).__name__}): {exc}")
            print("Check Gmail Drafts before trying again. No automatic retry.")
            return "skipped"

        print(f"Draft saved to Gmail. Draft ID: {result.get('id', '(not returned)')}")
        print("No email was sent.")
        return "saved"


def main(gmail_service=None):
    service = gmail_service if gmail_service is not None else get_gmail_service()
    my_email = service.users().getProfile(userId="me").execute()[
        "emailAddress"
    ].lower()
    df = fetch_emails(gmail_service=service)
    if df.empty:
        print("No emails found for the configured date range.")
        print("No Gmail drafts created or emails sent.")
        return

    assessments = assess_inbox(df, mailbox_email=my_email)
    candidates = find_candidates(df, my_email, assessments, gmail_service=service)
    print("\n=== BATCH DRAFT REVIEW ===")
    print(f"Emails retrieved:              {len(df)}")
    print(f"Successfully assessed:        {len(assessments)}")
    print(f"AI-recommended replies:       {sum(a['needs_reply'] for a in assessments.values())}")
    print(f"Eligible conversations:       {len(candidates)}")

    if not candidates:
        print("No eligible conversations. No Gmail drafts created or sent.")
        return

    print("\nGenerating proposals for eligible conversations...")
    proposals = []
    generation_failures = 0
    for i, candidate in enumerate(candidates, start=1):
        print(f"[{i}/{len(candidates)}] {candidate['subject']}", flush=True)
        try:
            generated = generate_reply(candidate)
            reply = generated.strip() if generated else None
            if not reply or reply.upper() == "NO_REPLY":
                reply = None
        except Exception as exc:
            generation_failures += 1
            print(f"  AI generation failed ({type(exc).__name__}): {exc}")
            reply = None
        proposals.append((candidate, reply))

    print("\nProposals are ready for individual review.")
    print("No drafts are saved until you explicitly confirm each one.")
    counts = {"saved": 0, "skipped": 0, "quit": 0}

    for i, (candidate, reply) in enumerate(proposals, start=1):
        result = review_proposal(i, len(proposals), candidate, reply, my_email, gmail_service=service)
        counts[result] += 1
        if result == "quit":
            break

    print(f"\n{'=' * 72}")
    print("=== SESSION RESULTS ===")
    print(f"Gmail drafts saved:       {counts['saved']}")
    print(f"Proposals skipped:        {counts['skipped']}")
    print(f"Generation errors:        {generation_failures}")
    print(f"Review stopped early:     {'yes' if counts['quit'] else 'no'}")
    print("Gmail emails sent:       0 (this script has no sending operation)")


if __name__ == "__main__":
    main()
