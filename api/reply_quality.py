"""Deterministic quality checks for AI-generated email replies.

No Gmail, OpenAI, network, or draft-write operations.
These checks are supplementary; they cannot prove factual accuracy.
"""

import re
from dataclasses import dataclass

from api.reply_planning import ReplyPlan


@dataclass(frozen=True)
class QualityFinding:
    code: str
    message: str


# Patterns indicate common drafting failures, not every possible failure.
GENERIC_DEFERRALS = (
    r"\bi (?:will|can) (?:provide|share) (?:more )?"
    r"(?:information|details) (?:later|soon)\b",
    r"\bi (?:will|can) (?:share|provide) my "
    r"(?:experience|capabilities)\b",
    r"\bi need to (?:provide|share) (?:some )?"
    r"(?:information|details)\b",
    r"\bi need to check my (?:schedule|availability)\b",
)

FOLLOW_UP_PROMISES = (
    r"\bi(?:'ll| will) get back to you\b",
    r"\bi(?:'ll| will) follow up\b",
    r"\bi(?:'ll| will) send (?:it|them|the "
    r"(?:file|document|attachment))\b",
)

SIGNATURES = (
    r"(?im)^\s*(?:best|best regards|kind regards|"
    r"regards|sincerely),?\s*$",
    r"(?i)\[(?:your name|name|signature)\]",
)

PLACEHOLDER_PATTERN = re.compile(r"\[[A-Z][A-Z0-9 _/-]{2,100}\]")


def validate_reply_quality(
    reply: str,
    plan: ReplyPlan,
) -> list[QualityFinding]:
    """Return potential quality failures without modifying the draft."""
    if not isinstance(reply, str):
        raise TypeError("reply must be a string")
    if not isinstance(plan, ReplyPlan):
        raise TypeError("plan must be a ReplyPlan")

    findings = []

    if not reply.strip() or len(reply) > 8000:
        findings.append(
            QualityFinding("INVALID_REPLY", "Reply is empty or too long.")
        )
        return findings

    required = sum(
        request.status == "needs_owner_input"
        for request in plan.requests
    )
    placeholders = PLACEHOLDER_PATTERN.findall(reply)

    signature_placeholders = {
        "[YOUR NAME]",
        "[NAME]",
        "[SIGNATURE]",
        "[YOUR SIGNATURE]",
    }

    valid_placeholders = [
        placeholder.upper()
        for placeholder in placeholders
        if placeholder.upper() not in signature_placeholders
    ]

    found = len(valid_placeholders)
    distinct_found = len(set(valid_placeholders))

    if found < required:
        findings.append(
            QualityFinding(
                "MISSING_OWNER_INPUT",
                f"Expected at least {required} editable placeholders; "
                f"found {found}.",
            )
        )

    if distinct_found < required and found >= required:
        findings.append(
            QualityFinding(
                "DUPLICATE_OWNER_INPUT",
                f"Expected {required} distinct owner-input placeholders; "
                f"found {distinct_found}.",
            )
        )

    for pattern in GENERIC_DEFERRALS:
        if re.search(pattern, reply, re.IGNORECASE):
            findings.append(
                QualityFinding(
                    "GENERIC_DEFERRAL",
                    "Draft describes providing an answer later "
                    "instead of addressing the request.",
                )
            )
            break

    for pattern in FOLLOW_UP_PROMISES:
        if re.search(pattern, reply, re.IGNORECASE):
            findings.append(
                QualityFinding(
                    "UNAUTHORIZED_PROMISE",
                    "Draft contains a potentially unauthorized commitment.",
                )
            )
            break

    for pattern in SIGNATURES:
        if re.search(pattern, reply):
            findings.append(
                QualityFinding(
                    "UNWANTED_SIGNATURE",
                    "Draft contains an unwanted sign-off or signature.",
                )
            )
            break

    return findings
