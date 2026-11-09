"""Validated intermediate representation for AI email reply planning.

Pure data models. No Gmail calls, OpenAI calls, or draft writes.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ReplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    request: str = Field(min_length=1, max_length=1000)

    kind: Literal[
        "question",
        "action",
        "scheduling",
        "information",
    ]

    status: Literal["supported", "needs_owner_input"]

    supporting_evidence: str | None = Field(default=None, max_length=2000)

    owner_input_needed: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def validate_evidence(self):
        if self.status == "supported":
            if not self.supporting_evidence:
                raise ValueError("PLAN_SUPPORTED_MISSING_EVIDENCE")
            if self.owner_input_needed is not None:
                raise ValueError("PLAN_SUPPORTED_HAS_OWNER_INPUT")
        else:
            if not self.owner_input_needed:
                raise ValueError("PLAN_OWNER_INPUT_MISSING")
            if self.supporting_evidence is not None:
                raise ValueError("PLAN_OWNER_INPUT_HAS_EVIDENCE")
        return self


class ReplyPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requests: list[ReplyRequest] = Field(
        min_length=0,
        max_length=20,
    )
