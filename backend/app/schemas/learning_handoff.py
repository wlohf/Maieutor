"""The card is a reported teaching position, never an assessment."""
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

Id = Annotated[int, Field(strict=True, ge=1, le=2147483647)]
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=180)]
Line = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400)]
Version = Annotated[int, Field(strict=True, ge=0, le=2147483647)]
Zone = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


class EvidenceRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Literal["note", "anki_card", "concept", "task", "evaluation", "session", "roadmap"]
    id: Id


class HandoffContent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stage: Short
    teaching_round: Annotated[int, Field(strict=True, ge=1, le=99)] | None = None
    next_lesson: Short
    completed: list[Line] = Field(default_factory=list, max_length=12)
    pending_verification: list[Line] = Field(default_factory=list, max_length=12)
    next_step: Line
    evidence_refs: list[EvidenceRef] = Field(default_factory=list, max_length=64)

    @field_validator("completed", "pending_verification", "evidence_refs")
    @classmethod
    def distinct(cls, items):
        return list(dict.fromkeys(items))


class HandoffSave(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal_id: Id
    card: HandoffContent
    study_date: date | None = None
    time_zone: Zone | None = None
    expected_version: Version | None = None


class HandoffNextStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope_key: str = Field(pattern=r"^(goal|conversation):[1-9][0-9]{0,9}$")
    study_date: date
    expected_version: Version
    next_step: Line | None
    cancel_directive_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)] | None = None
