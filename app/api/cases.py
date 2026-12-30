"""Case search and viewer (no AI). Routers validate and delegate."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from kenya_case_research.tools import MIN_QUOTE_CHARS

from app.api.deps import ServicesDep, SessionDep, require_role
from app.core.auth import Principal, Role
from app.schemas.cases import CaseOut, CasePage, QuoteContext
from app.schemas.common import ProblemDetails
from app.services.cases import CaseService

router = APIRouter(
    prefix="/cases",
    tags=["cases"],
    responses={
        401: {"model": ProblemDetails},
        403: {"model": ProblemDetails},
        404: {"model": ProblemDetails},
    },
)
CaseReader = Annotated[Principal, Depends(require_role(Role.ADVOCATE, Role.ADMIN))]


def get_case_service(
    principal: CaseReader, session: SessionDep, services: ServicesDep
) -> CaseService:
    return CaseService(session, principal, services.source_for)


CaseServiceDep = Annotated[CaseService, Depends(get_case_service)]


@router.get("", response_model=CasePage, summary="Search or browse the firm's judgments")
def list_cases(
    service: CaseServiceDep,
    query: Annotated[str | None, Query(max_length=500)] = None,
    court: Annotated[str | None, Query(pattern=r"^[A-Za-z]{3,10}$")] = None,
    year_from: Annotated[int | None, Query(ge=1800, le=2200)] = None,
    year_to: Annotated[int | None, Query(ge=1800, le=2200)] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    cursor: Annotated[str | None, Query(max_length=300)] = None,
) -> CasePage:
    """With `query`: keyword search, best match first. Without: newest first. Only the firm
    in the token is searched."""
    return service.list(
        query=query,
        court=court,
        year_from=year_from,
        year_to=year_to,
        limit=limit,
        cursor=cursor,
    )


@router.get("/{citation}", response_model=CaseOut, summary="Read a judgment")
def get_case(citation: str, service: CaseServiceDep) -> CaseOut:
    """`citation` is the neutral citation, URL-encoded, e.g. `%5B2021%5D%20KECA%20100%20(KLR)`."""
    return service.get(citation)


@router.get(
    "/{citation}/context", response_model=QuoteContext, summary="A quoted passage in context"
)
def get_context(
    citation: str,
    service: CaseServiceDep,
    quote: Annotated[str, Query(min_length=MIN_QUOTE_CHARS, max_length=2000)],
) -> QuoteContext:
    """The passage in the judgment's own wording, with the text before and after it."""
    return service.context(citation, quote)
