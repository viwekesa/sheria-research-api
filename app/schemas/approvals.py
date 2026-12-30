from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator


class DecisionIn(BaseModel):
    decision: Literal["approve", "deny"]
    note: str | None = Field(default=None, max_length=2000, description="Kept in the audit trail")


class BatchItemIn(DecisionIn):
    approval_id: UUID


class BatchDecisionIn(BaseModel):
    decisions: list[BatchItemIn] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def _no_duplicates(self) -> "BatchDecisionIn":
        ids = [d.approval_id for d in self.decisions]
        if len(ids) != len(set(ids)):
            raise ValueError("an approval may appear only once per batch")
        return self
