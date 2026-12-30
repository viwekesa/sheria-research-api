from pydantic import BaseModel, Field


class CaseSummary(BaseModel):
    citation: str
    title: str
    court: str
    year: int
    weight: str = Field(description="Binding or persuasive weight, computed in code")
    snippet: str | None = None
    relevance_score: int | None = None


class CasePage(BaseModel):
    items: list[CaseSummary]
    next_cursor: str | None


class CaseOut(BaseModel):
    citation: str
    title: str
    court: str
    year: int
    weight: str
    text: str


class QuoteContext(BaseModel):
    """The passage in the judgment's own wording, with the text around it."""

    before: str
    match: str
    after: str
