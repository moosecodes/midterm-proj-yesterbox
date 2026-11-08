"""Structured reply output models.

Pure validation models. No Gmail, OpenAI, or network operations.
"""

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ReplyAnswer(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    request_id: str = Field(pattern=r"^R[1-9][0-9]*$")
    text: str = Field(min_length=1, max_length=2000)
    placeholder: str | None = Field(
        default=None,
        pattern=r"^\[[A-Z][A-Z0-9 _/-]{2,100}\]$",
    )

    @model_validator(mode="after")
    def placeholder_must_appear_in_text(self):
        if self.placeholder and self.placeholder not in self.text:
            raise ValueError(
                "Declared placeholder must appear in response text"
            )
        return self


class StructuredReply(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    greeting: str = Field(default="", max_length=300)
    answers: list[ReplyAnswer] = Field(
        default_factory=list,
        max_length=20,
    )
    closing: str = Field(default="", max_length=500)


def validate_reply_mapping(reply: StructuredReply, plan) -> None:
    """Validate one-to-one coverage against a ReplyPlan.

    Raises ValueError for incomplete or inconsistent mappings.
    Does not establish semantic relevance or factual correctness.
    """
    from api.reply_planning import ReplyPlan
    from api.reply_quality import PLACEHOLDER_PATTERN

    if not isinstance(reply, StructuredReply):
        raise TypeError("reply must be a StructuredReply")
    if not isinstance(plan, ReplyPlan):
        raise TypeError("plan must be a ReplyPlan")

    expected_ids = {
        f"R{i}"
        for i in range(1, len(plan.requests) + 1)
    }

    actual_ids = [answer.request_id for answer in reply.answers]

    if len(actual_ids) != len(set(actual_ids)):
        raise ValueError("Duplicate request IDs")

    if set(actual_ids) != expected_ids:
        raise ValueError("Missing or unexpected request IDs")

    answers_by_id = {
        answer.request_id: answer
        for answer in reply.answers
    }

    used_placeholders = set()

    for i, request in enumerate(plan.requests, start=1):
        answer = answers_by_id[f"R{i}"]
        placeholders = PLACEHOLDER_PATTERN.findall(answer.text)

        if request.status == "needs_owner_input":
            if not answer.placeholder:
                raise ValueError(f"R{i} requires an owner-input placeholder")

            if placeholders != [answer.placeholder]:
                raise ValueError(f"R{i} has inconsistent placeholders")

            if answer.placeholder in used_placeholders:
                raise ValueError("Placeholder reused across requests")

            used_placeholders.add(answer.placeholder)

        else:
            if answer.placeholder is not None or placeholders:
                raise ValueError(
                    f"R{i} must not contain an owner-input placeholder"
                )
