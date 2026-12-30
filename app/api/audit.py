"""Audit trail for compliance. Read-only: the table is append-only."""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.deps import CompliancePrincipal, SessionDep
from app.schemas.audit import AuditPage
from app.schemas.common import ProblemDetails
from app.services.audit_query import AuditQueryService

router = APIRouter(
    prefix="/audit",
    tags=["audit"],
    responses={401: {"model": ProblemDetails}, 403: {"model": ProblemDetails}},
)


def get_audit_service(principal: CompliancePrincipal, session: SessionDep) -> AuditQueryService:
    return AuditQueryService(session, principal)


@router.get("", response_model=AuditPage, summary="Audit events for the firm, newest first")
def list_audit(
    service: Annotated[AuditQueryService, Depends(get_audit_service)],
    run_id: uuid.UUID | None = None,
    actor: Annotated[str | None, Query(max_length=36, description="A user id or `system`")] = None,
    event: Annotated[str | None, Query(max_length=60, pattern=r"^[a-z_.]+$")] = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query(max_length=300)] = None,
) -> AuditPage:
    """Only the firm in the token is visible. Detail never contains the raw question."""
    return service.list(
        run_id=run_id,
        actor=actor,
        event=event,
        ts_from=from_,
        ts_to=to,
        limit=limit,
        cursor=cursor,
    )
