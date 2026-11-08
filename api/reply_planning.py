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
                raise ValueError("Supported requests require evidence")
            if self.owner_input_needed is not None:
                raise ValueError("Supported requests cannot require owner input")
        else:
            if not self.owner_input_needed:
                raise ValueError("Unknown answers require an owner input description")
            if self.supporting_evidence is not None:
                raise ValueError(
                    "Requests needing owner input cannot claim supporting evidence"
                )
        return self


class ReplyPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requests: list[ReplyRequest] = Field(
        min_length=0,
        max_length=20,
    )
