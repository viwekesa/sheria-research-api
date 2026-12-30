"""Case search and viewing without the AI. Uses the same per-firm `CaseSource` as the engine,
so what an advocate searches is exactly what the model can read. The firm always comes from
the authenticated principal.

Search text is typed by an advocate and may be sensitive: it is never logged."""

import base64
import binascii

from kenya_case_research.courts import authority_for
from kenya_case_research.logs import get_logger
from kenya_case_research.quotes import locate_quote
from kenya_case_research.sources import Case
from sqlalchemy.orm import Session

from app.core.auth import Principal
from app.core.errors import ProblemError
from app.db.cases import CaseRepo
from app.db.models import CaseRecord
from app.schemas.cases import CaseOut, CasePage, CaseSummary, QuoteContext
from app.services.views import SourceFactory

log = get_logger(__name__)
MAX_OFFSET = 1000


def _invalid_cursor() -> ProblemError:
    return ProblemError("request.invalid_cursor", "Invalid cursor", 422)


def _encode(kind: str, value: str) -> str:
    return base64.urlsafe_b64encode(f"{kind}:{value}".encode()).decode()


def _decode(cursor: str, kind: str) -> str:
    try:
        raw = base64.urlsafe_b64decode(cursor.encode()).decode()
    except (binascii.Error, UnicodeDecodeError) as e:
        raise _invalid_cursor() from e
    prefix, _, value = raw.partition(":")
    if prefix != kind:  # a search cursor cannot be replayed against a browse list, or back
        raise _invalid_cursor()
    return value


class CaseService:
    def __init__(self, session: Session, principal: Principal, source_for: SourceFactory) -> None:
        self._s, self._firm = session, principal.firm_id
        self._source = source_for(principal.firm_id)

    def list(
        self,
        *,
        query: str | None,
        court: str | None,
        year_from: int | None,
        year_to: int | None,
        limit: int,
        cursor: str | None,
    ) -> CasePage:
        court = court.upper() if court else None
        if query and query.strip():
            return self._search(query.strip(), court, year_from, year_to, limit, cursor)
        return self._browse(court, year_from, year_to, limit, cursor)

    def get(self, citation: str) -> CaseOut:
        case = self._case(citation)
        court, weight = authority_for(case.court_code)
        return CaseOut(
            citation=case.citation,
            title=case.title,
            court=court,
            year=case.year,
            weight=weight,
            text=case.text,
        )

    def context(self, citation: str, quote: str) -> QuoteContext:
        case = self._case(citation)
        found = locate_quote(case.text, quote)
        if found is None:
            log.info("quote_context_not_found", citation=case.citation)
            raise ProblemError(
                "quote.not_found",
                "The passage was not found in this judgment",
                404,
                "Quotes are matched ignoring case, spacing and curly quotes.",
            )
        before, match, after = found
        return QuoteContext(before=before, match=match, after=after)

    # --- internals -----------------------------------------------------------------------

    def _case(self, citation: str) -> Case:
        case = self._source.get(citation)
        if case is None:  # unknown, or another firm's: indistinguishable by design
            raise ProblemError("case.not_found", "Case not found", 404)
        return case

    def _search(
        self,
        query: str,
        court: str | None,
        year_from: int | None,
        year_to: int | None,
        limit: int,
        cursor: str | None,
    ) -> CasePage:
        offset = self._offset(cursor)
        hits = self._source.search(query, court, year_from, year_to, offset + limit + 1)
        page = hits[offset : offset + limit]
        log.info("cases_searched", query_chars=len(query), hits=len(page), offset=offset)
        items = [
            CaseSummary(
                citation=h["citation"],
                title=h["title"],
                court=h["court"],
                year=h["year"],
                weight=h["authority"],
                snippet=h["snippet"],
                relevance_score=h["relevance_score"],
            )
            for h in page
        ]
        more = len(hits) > offset + limit
        return CasePage(
            items=items, next_cursor=_encode("s", str(offset + limit)) if more else None
        )

    @staticmethod
    def _offset(cursor: str | None) -> int:
        if not cursor:
            return 0
        value = _decode(cursor, "s")
        if not value.isdigit() or int(value) > MAX_OFFSET:
            raise _invalid_cursor()
        return int(value)

    def _browse(
        self,
        court: str | None,
        year_from: int | None,
        year_to: int | None,
        limit: int,
        cursor: str | None,
    ) -> CasePage:
        after: tuple[int, str] | None = None
        if cursor:
            year, _, key = _decode(cursor, "b").partition("|")
            if not year.isdigit() or not key:
                raise _invalid_cursor()
            after = (int(year), key)
        rows = CaseRepo(self._s, self._firm).browse(
            court_code=court, year_from=year_from, year_to=year_to, limit=limit + 1, after=after
        )
        page = rows[:limit]
        nxt = _encode("b", f"{page[-1].year}|{page[-1].case_key}") if len(rows) > limit else None
        return CasePage(items=[_summary(r) for r in page], next_cursor=nxt)


def _summary(row: CaseRecord) -> CaseSummary:
    court, weight = authority_for(row.court_code)
    return CaseSummary(
        citation=row.citation, title=row.title, court=court, year=row.year, weight=weight
    )
