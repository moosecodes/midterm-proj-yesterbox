"""Assess every fetched email, reusing valid same-day results where allowed.

Read-only with respect to Gmail: this module never drafts or sends. It is the
single assessment entry point for the API (legacy single-user mode) and the
background worker (multi-user mode).
"""

from assessment_cache import AssessmentCache
from email_assessment import assess_email
from legacy.gmail_auth import get_gmail_service
from yesterbox_ai import MODEL


def _budget_errors():
    """AI spending-limit errors, which must stop a run instead of being skipped."""
    try:
        from api.quota import BudgetConfigurationError, BudgetExceeded
    except ImportError:  # running without the api package
        return ()
    return (BudgetExceeded, BudgetConfigurationError)


_BUDGET_ERRORS = _budget_errors()


def assess_inbox(df, mailbox_email=None, owner_id=None):
    """Assess every email; reuse valid same-day results when available.

    owner_id is the authenticated internal account ID. In multi-user mode
    results are cached only when it is given, in that account's own store.

    Cache failures are nonfatal: fall back to OpenAI. Invalid assessments
    are not cached and cannot become AI reply recommendations.
    """
    import os

    assessments = {}
    total = len(df)
    hits = 0
    misses = 0
    cache = None
    print("\n=== ASSESSING ALL FETCHED EMAILS ===")

    # The legacy cache table has no owner_id, so one account's results could
    # not be told apart from another's. In multi-user mode, never read or write it:
    # use the owner-scoped store, and only for an authenticated owner.
    multiuser = os.getenv("YESTERBOX_MULTIUSER") == "1"
    caching = os.getenv("YESTERBOX_DISABLE_CACHE") != "1"
    if caching and multiuser and owner_id and mailbox_email:
        try:
            from api.assessment_store import OwnerAssessmentCache
            cache = OwnerAssessmentCache(owner_id, mailbox_email, model=MODEL)
        except Exception as exc:
            print(f"  Cache unavailable ({type(exc).__name__}); using live assessments.")
    elif caching and not multiuser:
        try:
            mailbox = mailbox_email or get_gmail_service().users().getProfile(userId="me").execute()["emailAddress"]
            cache = AssessmentCache(mailbox, model=MODEL)
        except Exception as exc:
            print(f"  Cache unavailable ({type(exc).__name__}); using live assessments.")

    try:
        for i, (message_id, row) in enumerate(df.iterrows(), start=1):
            cached = None
            if cache is not None:
                try:
                    cached = cache.get(message_id, row)
                except Exception as exc:
                    print(f"  Cache read failed ({type(exc).__name__}); reassessing.")

            if cached is not None:
                assessments[message_id] = cached
                hits += 1
                print(f"[{i}/{total}] [cached] (subject withheld)", flush=True)
                continue

            misses += 1
            print(f"[{i}/{total}] [OpenAI] (subject withheld)", flush=True)
            try:
                assessments[message_id] = assess_email(row)
            except _BUDGET_ERRORS:
                # A spending-limit stop is not a per-message failure: every
                # remaining message would fail the same way. Let the caller
                # report it once, by name, instead of "0 assessed".
                raise
            except Exception as exc:
                # Continue; a failed assessment is never considered approval.
                print(f"  Assessment failed ({type(exc).__name__}); details withheld.")
                continue

            if cache is not None:
                try:
                    cache.put(message_id, row, assessments[message_id])
                except Exception as exc:
                    print(f"  Cache write failed ({type(exc).__name__}); assessment still valid.")
    finally:
        if cache is not None:
            cache.close()

    print(f"Assessment cache: {hits} reused, {misses} assessed live.")
    return assessments
