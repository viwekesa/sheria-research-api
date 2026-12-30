"""Admin ingest of judgments. This is the only way a judgment enters the system, from files
the firm lawfully holds. Nothing here, or anywhere else in the service, fetches from the
internet (rule 3).

Each file gets its own result, so one bad file never blocks the rest. Every ingested or
skipped file is audited with who did it."""

from dataclasses import dataclass
from pathlib import PurePosixPath

from kenya_case_research.courts import COURT_LEVELS, authority_for
from kenya_case_research.logs import get_logger
from kenya_case_research.ports import Clock
from kenya_case_research.sources import parse_judgment
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth import Principal
from app.core.errors import ProblemError
from app.db.audit import AuditRepo
from app.db.cases import CaseRepo
from app.schemas.admin import (
    CorpusStats,
    CourtCount,
    FileResult,
    IngestReport,
    IngestStatus,
    SkippedFile,
    YearCount,
)
from app.services.audit import AuditWriter
from app.services.corpus import JudgmentStore, StoreError, store_case

log = get_logger(__name__)
SKIPPED_EVENT = "case_skipped"
INGESTED_EVENT = "case_ingested"


@dataclass(frozen=True)
class UploadLimits:
    max_files: int
    max_bytes: int


@dataclass(frozen=True)
class Upload:
    filename: str
    data: bytes  # at most `max_bytes + 1`: one extra byte is enough to detect "too large"


def safe_name(filename: str) -> str:
    """Just the file's own name: no directories, bounded length."""
    return PurePosixPath(filename.replace("\\", "/")).name[:200] or "unnamed"


class CorpusAdminService:
    def __init__(
        self,
        session: Session,
        principal: Principal,
        *,
        store: JudgmentStore,
        clock: Clock,
        limits: UploadLimits,
    ) -> None:
        self._s, self._p, self._store, self._clock, self._limits = (
            session,
            principal,
            store,
            clock,
            limits,
        )
        self._audit = AuditWriter(session, clock, principal.firm_id)

    def ingest(self, uploads: list[Upload]) -> IngestReport:
        if not uploads:
            raise ProblemError("upload.no_files", "No files were uploaded", 422)
        if len(uploads) > self._limits.max_files:
            raise ProblemError(
                "upload.too_many_files",
                "Too many files in one upload",
                422,
                f"At most {self._limits.max_files} files per request.",
            )
        results = [self._ingest_one(u) for u in uploads]
        self._s.commit()
        counts: dict[IngestStatus, int] = {}
        for r in results:
            counts[r.status] = counts.get(r.status, 0) + 1
        log.info("corpus_ingest_done", files=len(results), **counts)
        return IngestReport(results=results, counts=counts)

    def stats(self) -> CorpusStats:
        repo = CaseRepo(self._s, self._p.firm_id)
        by_court = [
            CourtCount(court_code=code, court=authority_for(code)[0], count=n)
            for code, n in repo.count_by_court()
        ]
        skipped = AuditRepo(self._s, self._p.firm_id).recent(SKIPPED_EVENT, 50)
        return CorpusStats(
            total=sum(c.count for c in by_court),
            by_court=by_court,
            by_year=[YearCount(year=y, count=n) for y, n in repo.count_by_year()],
            recent_skipped=[
                SkippedFile(filename=r.detail["filename"], reason=r.detail["reason"], at=r.ts)
                for r in skipped
            ],
        )

    # --- one file -----------------------------------------------------------------------

    def _ingest_one(self, up: Upload) -> FileResult:
        name = safe_name(up.filename)
        text, reason = self._decode(name, up.data)
        if text is None:
            return self._skip(name, "rejected", reason)
        case = parse_judgment(text, PurePosixPath(name).stem)
        if case is None:
            return self._skip(name, "skipped_no_citation", "no_neutral_citation")
        try:
            with self._s.begin_nested():  # a savepoint: a duplicate must not undo other files
                added = store_case(
                    self._s,
                    self._store,
                    self._clock,
                    self._p.firm_id,
                    case,
                    ingested_by=self._p.user_id,
                )
        except IntegrityError:  # two uploads of one judgment raced; the other won
            added = False
        except (StoreError, OSError):
            log.error("corpus_store_failed", citation=case.citation, exc_info=True)
            return self._skip(name, "rejected", "storage_error")
        if not added:
            return FileResult(filename=name, status="duplicate", citation=case.citation)
        self._audit.record(
            INGESTED_EVENT,
            {"citation": case.citation, "filename": name, "chars": len(text)},
            actor_id=self._p.user_id,
        )
        warnings = [] if case.court_code in COURT_LEVELS else ["unrecognised_court_code"]
        return FileResult(
            filename=name, status="ingested", citation=case.citation, warnings=warnings
        )

    def _decode(self, name: str, data: bytes) -> tuple[str | None, str]:
        if not name.lower().endswith(".txt"):
            return None, "not_txt"
        if len(data) > self._limits.max_bytes:
            return None, "too_large"
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            return None, "not_utf8"
        if "\x00" in text:
            return None, "not_text"
        return text, ""

    def _skip(self, name: str, status: IngestStatus, reason: str) -> FileResult:
        self._audit.record(
            SKIPPED_EVENT, {"filename": name, "reason": reason}, actor_id=self._p.user_id
        )
        if status == "rejected":
            return FileResult(filename=name, status=status, reason=reason)
        return FileResult(filename=name, status=status)
