"""Render validated structured replies as plain-text email previews.

No Gmail operations, AI requests, or draft writes.
"""

from api.reply_mapping import StructuredReply, validate_reply_mapping
from api.reply_planning import ReplyPlan
from api.reply_quality import validate_reply_quality


def render_structured_reply(
    reply: StructuredReply,
    plan: ReplyPlan,
    *,
    verify_semantics: bool = False,
) -> str:
    """Validate and render a structured reply as plain text.

    Production callers must enable semantic verification explicitly.
    """
    validate_reply_mapping(reply, plan)

    if verify_semantics:
        from api.reply_semantic_validator import validate_reply_semantics
        validate_reply_semantics(reply, plan)

    # Render in request order, regardless of AI-generated array order.
    answers_by_id = {
        answer.request_id: answer.text.strip()
        for answer in reply.answers
    }

    sections = []

    if reply.greeting.strip():
        sections.append(reply.greeting.strip())

    for index in range(1, len(plan.requests) + 1):
        sections.append(answers_by_id[f"R{index}"])

    if reply.closing.strip():
        sections.append(reply.closing.strip())

    text = "\n\n".join(sections).strip()

    findings = validate_reply_quality(text, plan)

    if findings:
        codes = ", ".join(finding.code for finding in findings)
        raise ValueError(
            f"Rendered reply failed quality validation: {codes}"
        )

    return text
