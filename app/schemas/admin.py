from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

IngestStatus = Literal["ingested", "skipped_no_citation", "duplicate", "rejected"]


class FileResult(BaseModel):
    filename: str
    status: IngestStatus
    citation: str | None = None
    reason: str | None = Field(
        default=None,
        description="For `rejected`: not_txt, too_large, not_utf8, not_text or storage_error",
    )
    warnings: list[str] = Field(
        default_factory=list, description="`unrecognised_court_code`: its weight reads 'check'"
    )


class IngestReport(BaseModel):
    results: list[FileResult]
    counts: dict[IngestStatus, int]


class CourtCount(BaseModel):
    court_code: str
    court: str
    count: int


class YearCount(BaseModel):
    year: int
    count: int


class SkippedFile(BaseModel):
    filename: str
    reason: str
    at: datetime


class CorpusStats(BaseModel):
    total: int
    by_court: list[CourtCount]
    by_year: list[YearCount]
    recent_skipped: list[SkippedFile]
