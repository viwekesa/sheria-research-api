from datetime import datetime
from typing import Literal
from uuid import UUID

from kenya_case_research.state import RunStatus
from pydantic import BaseModel, Field, model_validator

from app.core.auth import Role  # noqa: F401  (re-exported for schema consumers)

CitationStatus = Literal["VERIFIED", "PARTIAL", "UNVERIFIED"]


class CreateRunIn(BaseModel):
    """`question` is raw text: it is redacted in memory and then discarded, never stored."""

    question: str = Field(min_length=1, max_length=10_000)
    matter_ref: str | None = Field(default=None, max_length=100)


class OutboundIn(BaseModel):
    decision: Literal["send", "edit", "cancel"]
    revised_question: str | None = Field(default=None, min_length=1, max_length=10_000)

    @model_validator(mode="after")
    def _edit_needs_text(self) -> "OutboundIn":
        if self.decision == "edit" and not self.revised_question:
            raise ValueError("revised_question is required when decision is 'edit'")
        if self.decision != "edit" and self.revised_question is not None:
            raise ValueError("revised_question is only allowed when decision is 'edit'")
        return self


class RedactionOut(BaseModel):
    label: Literal["KRA_PIN", "EMAIL", "PHONE", "ID_NUMBER"]
    count: int


class CaseRef(BaseModel):
    citation: str
    title: str
    court: str
    weight: str


class ApprovalOut(BaseModel):
    id: UUID
    kind: Literal["authority"] = "authority"
    case: CaseRef
    proposition: str
    quoted_passage: str  # already verified verbatim by the server
    relevance: str
    expires_at: datetime


class AuthorityOut(BaseModel):
    citation: str
    proposition: str
    quote: str
    note: str


class CitationAuditRow(BaseModel):
    citation: str
    status: CitationStatus


class ResearchNote(BaseModel):
    markdown: str
    authorities: list[AuthorityOut]
    citation_audit: list[CitationAuditRow]
    disclaimer: str


class RunOut(BaseModel):
    id: UUID
    status: RunStatus
    matter_ref: str | None
    redacted_question: str  # the only form of the question the server keeps
    redactions: list[RedactionOut]
    pending_approvals: list[ApprovalOut]
    note: ResearchNote | None  # populated when status is `completed`
    failure_reason: str | None
    created_at: datetime
    updated_at: datetime
    expires_at: datetime | None


class RunPage(BaseModel):
    items: list[RunOut]
    next_cursor: str | None
