"""Yesterbox: deterministic, rule-based grounding check for AI-drafted replies.

Purpose: catch the kinds of unsupported statements an LLM judge can miss,
such as claiming to have received or reviewed documents that Yesterbox cannot
see, claiming completed work, or introducing dates, times, or amounts that are
not in the original email.

Safety properties:
- Pure text processing. Imports no Gmail, OpenAI, or network code.
- Advisory only. It never blocks, approves, edits, or saves anything.
- Deliberately conservative: it prefers a false warning over a missed one.
- A clean result is NOT proof that a draft is accurate. Yesterbox reads only
  the text body of an email, so it cannot see attachments.
"""

import re

# Things a person can "receive" or "review" that are more than the email itself.
_ITEM_NOUNS = (
    r"requirements?|documents?|documentation|files?|attachments?|reports?|"
    r"spreadsheets?|contracts?|agreements?|invoices?|proposals?|drafts?|"
    r"materials?|slides?|decks?|pdfs?|specs?|specifications?|forms?|"
    r"paperwork|records|photos?|images?|data|application|applications"
)
_MODIFIERS = (
    r"the|your|these|those|all|updated|attached|new|revised|latest|final|"
    r"project|requested|above|following|detailed|signed|completed"
)

_RECEIPT_ITEM = re.compile(
    rf"\b(?:receipt\s+of|received|got|opened|downloaded|seen)\s+"
    rf"(?:(?:{_MODIFIERS})\s+){{0,4}}(?:{_ITEM_NOUNS})\b",
    re.IGNORECASE,
)

_THANKS_SENDING = re.compile(
    r"\bthank(?:s|\s+you)\s+for\s+(?:sending|attaching|forwarding|providing|"
    r"sharing|submitting)\b([^.!?\n]{0,60})",
    re.IGNORECASE,
)
_THANKS_SENDING_OK = re.compile(
    r"\b(?:email|e-mail|message|note|update|reply|response)\b", re.IGNORECASE
)

_COMPLETED_ACTION = re.compile(
    r"\b(?:I(?:\s+have|'ve)?|we(?:\s+have|'ve)?)\s+(?:already\s+)?"
    r"(?:reviewed(?!\s+(?:your|the)\s+(?:email|e-mail|message|note)\b)|"
    r"read(?!\s+(?:your|the)\s+(?:email|e-mail|message|note)\b)|"
    r"completed|finished|submitted|sent|filed|paid|booked|scheduled|"
    r"updated|forwarded|signed|processed|approved|fixed|resolved)\b",
    re.IGNORECASE,
)

# Gmail drafts created by Yesterbox are plain text: they can never contain
# an attachment, so any claim to attach something is false.
_ATTACHMENT_CLAIM = re.compile(
    r"\b(?:I(?:\s+have|'ve|\s+am|'m)?\s+attach(?:ed|ing)|"
    r"(?:please\s+)?find\s+(?:the\s+)?attach(?:ed|ment)|"
    r"see\s+(?:the\s+)?attach(?:ed|ment)|"
    r"attached\s+(?:is|are|you(?:'ll|\s+will)\s+find)|"
    r"I(?:'ve|\s+have)\s+enclosed)\b",
    re.IGNORECASE,
)

_COMMITMENT = re.compile(
    r"\b(?:I|we)(?:'ll|\s+will|\s+can|\s+am\s+going\s+to|'m\s+going\s+to|"
    r"\s+plan\s+to|\s+would\s+be\s+happy\s+to|\s+would\s+be\s+glad\s+to)\s+"
    r"(?!not\b)[a-z]+",
    re.IGNORECASE,
)

_MONTHS = (
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|"
    r"nov(?:ember)?|dec(?:ember)?"
)
_TIME = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*([ap])\.?\s?m\b\.?", re.IGNORECASE)
_WEEKDAY = re.compile(
    r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    re.IGNORECASE,
)
_MONTH_DAY = re.compile(
    rf"\b({_MONTHS})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b", re.IGNORECASE
)
_NUMERIC_DATE = re.compile(r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}(?:/\d{2,4})?)\b")
_MONEY = re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?")


def _snippet(text, start, end, pad=0):
    text = re.sub(r"\s+", " ", text[max(0, start - pad):end + pad]).strip()
    return text if len(text) <= 90 else text[:87] + "..."


def _clause(text, start, limit=70):
    """Text from `start` to the end of its sentence, cut at a word boundary."""
    end = re.search(r"[.!?\n]", text[start:])
    clause = text[start:start + end.start()] if end else text[start:]
    clause = re.sub(r"\s+", " ", clause).strip()
    if len(clause) > limit:
        clause = clause[:limit].rsplit(" ", 1)[0] + "..."
    return clause


def _specifics(text):
    """Return {kind: set(normalized values)} for dates, times, and amounts."""
    times = set()
    for m in _TIME.finditer(text):
        hour, minute, meridiem = m.group(1), m.group(2) or "00", m.group(3).lower()
        times.add(f"{int(hour)}:{minute}{meridiem}m")
    return {
        "time": times,
        "weekday": {m.group(1).lower() for m in _WEEKDAY.finditer(text)},
        "date": (
            {(m.group(1)[:3].lower(), int(m.group(2))) for m in _MONTH_DAY.finditer(text)}
            | {m.group(0) for m in _NUMERIC_DATE.finditer(text)}
        ),
        "amount": {re.sub(r"[\s,]", "", m.group(0)) for m in _MONEY.finditer(text)},
    }


def _normalized_matches(text, regex, kind):
    """Yield (normalized value, snippet) for each specific found in a reply."""
    for m in regex.finditer(text):
        if kind == "time":
            value = f"{int(m.group(1))}:{m.group(2) or '00'}{m.group(3).lower()}m"
        elif kind == "weekday":
            value = m.group(1).lower()
        elif kind == "month_day":
            value = (m.group(1)[:3].lower(), int(m.group(2)))
        elif kind == "amount":
            value = re.sub(r"[\s,]", "", m.group(0))
        else:
            value = m.group(0)
        yield value, _snippet(text, m.start(), m.end())


def check_draft_grounding(original_body, reply):
    """Return a list of advisory findings for a proposed reply.

    Each finding is a dict: {"code", "evidence", "message"}.
    Raises TypeError for non-string input; callers must treat an exception as
    "check unavailable", never as "no problems".
    """
    if not isinstance(original_body, str) or not isinstance(reply, str):
        raise TypeError("original_body and reply must be strings")

    # LLMs often emit curly apostrophes (I’ll); treat them as straight ones.
    original_body = original_body.replace("’", "'")
    reply = reply.replace("’", "'")

    findings = []
    seen = set()

    def add(code, evidence, message, matched=None):
        # Deduplicate on the matched text, not the surrounding context.
        key = (code, (matched or evidence).lower())
        if key not in seen:
            seen.add(key)
            findings.append({"code": code, "evidence": evidence, "message": message})

    for m in _RECEIPT_ITEM.finditer(reply):
        add(
            "RECEIPT_OF_ITEM", _snippet(reply, m.start(), m.end()),
            "Claims receipt of a document/item, not just the email. Yesterbox "
            "cannot see attachments. Say you received the EMAIL unless you "
            "have actually opened the item.",
        )

    for m in _THANKS_SENDING.finditer(reply):
        if _THANKS_SENDING_OK.search(m.group(1) or ""):
            continue
        add(
            "THANKS_FOR_SENDING", _snippet(reply, m.start(), m.end()),
            "Thanks the sender for sending something that may not have arrived.",
        )

    for m in _COMPLETED_ACTION.finditer(reply):
        add(
            "COMPLETED_ACTION", _clause(reply, m.start()),
            "States that work was already done. Confirm this is true.",
            matched=m.group(0),
        )

    for m in _ATTACHMENT_CLAIM.finditer(reply):
        add(
            "ATTACHMENT_CLAIM", _snippet(reply, m.start(), m.end()),
            "Refers to an attachment, but Yesterbox drafts are text-only and "
            "contain no attachment.",
        )

    for m in _COMMITMENT.finditer(reply):
        add(
            "COMMITMENT", _clause(reply, m.start()),
            "Makes a promise or offer. Keep it only if you intend to do it.",
            matched=m.group(0),
        )

    original = _specifics(original_body)
    checks = (
        ("time", _TIME, "time", "time"),
        ("weekday", _WEEKDAY, "weekday", "weekday"),
        ("date", _MONTH_DAY, "month_day", "date"),
        ("date", _NUMERIC_DATE, "date", "date"),
        ("amount", _MONEY, "amount", "dollar amount"),
    )
    for orig_key, regex, kind, label in checks:
        for value, snippet in _normalized_matches(reply, regex, kind):
            if value not in original[orig_key]:
                add(
                    "UNSUPPORTED_SPECIFIC", snippet,
                    f"The {label} '{snippet}' does not appear in the original email.",
                )

    return findings


def print_grounding_check(findings):
    """Print findings in a consistent, clearly advisory format."""
    print("\n=== AUTOMATED GROUNDING CHECK (rule-based, advisory) ===")
    if not findings:
        print("No rule-based flags.")
    else:
        for finding in findings:
            print(f"FLAG [{finding['code']}]: \"{finding['evidence']}\"")
            print(f"  {finding['message']}")
    print(
        "This check is partial and cannot see attachments. Review the draft "
        "against the original email yourself."
    )


def report_grounding(original_body, reply):
    """Run and print the check. Never raises; failure is reported, not hidden.

    Returns the findings list, or None if the check could not run. The result
    never approves or blocks a draft: SAVE/CREATE/CONFIRM remain the only gates.
    """
    try:
        findings = check_draft_grounding(original_body, reply)
    except Exception as exc:  # advisory tool must not break the workflow
        print(
            f"\nWARNING: automated grounding check unavailable "
            f"({type(exc).__name__}). Review the draft manually."
        )
        return None
    print_grounding_check(findings)
    return findings
