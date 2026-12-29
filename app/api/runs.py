"""Run endpoints (Checkpoint 1). Routers validate and delegate; no business logic here."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Query, Response
from kenya_case_research.state import RunStatus

from app.api.deps import (
    ApprovalServiceDep,
    IdempotencyKeyHeader,
    RunServiceDep,
    ServicesDep,
)
from app.schemas.approvals import BatchDecisionIn, BatchItemIn, DecisionIn
from app.schemas.common import ProblemDetails
from app.schemas.runs import CreateRunIn, OutboundIn, ResearchNote, RunOut, RunPage
from app.services.approvals import DecisionResult

router = APIRouter(
    prefix="/runs",
    tags=["runs"],
    responses={
        401: {"model": ProblemDetails},
        403: {"model": ProblemDetails},
        404: {"model": ProblemDetails},
        409: {"model": ProblemDetails},
    },
)


@router.post("", status_code=201, response_model=RunOut, summary="Start a run (Checkpoint 1)")
def create_run(body: CreateRunIn, service: RunServiceDep) -> RunOut:
    """Redacts the question and returns the exact text that would be sent. Nothing leaves the
    firm until `POST /runs/{id}/outbound` with `decision: send`. The raw text is not stored."""
    return service.create(body)


@router.post("/{run_id}/outbound", response_model=RunOut, summary="Send, edit or cancel")
def decide_outbound(
    run_id: UUID,
    body: OutboundIn,
    service: RunServiceDep,
    services: ServicesDep,
    background: BackgroundTasks,
    response: Response,
    idempotency_key: IdempotencyKeyHeader = None,
) -> RunOut:
    result = service.outbound(run_id, body, idempotency_key)
    if result.replayed:
        response.headers["Idempotent-Replay"] = "true"
    if result.advance and services.advancer is not None:
        background.add_task(services.advancer.advance_run, run_id)
    return result.run


@router.get("/{run_id}", response_model=RunOut, summary="Get a run")
def get_run(run_id: UUID, service: RunServiceDep) -> RunOut:
    return service.get(run_id)


@router.get("", response_model=RunPage, summary="List your runs (newest first)")
def list_runs(
    service: RunServiceDep,
    status: RunStatus | None = None,
    matter_ref: Annotated[str | None, Query(max_length=100)] = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(max_length=300)] = None,
) -> RunPage:
    return service.list(
        status=status,
        matter_ref=matter_ref,
        created_from=from_,
        created_to=to,
        limit=limit,
        cursor=cursor,
    )


@router.post("/{run_id}/cancel", response_model=RunOut, summary="Cancel a run")
def cancel_run(
    run_id: UUID,
    service: RunServiceDep,
    response: Response,
    idempotency_key: IdempotencyKeyHeader = None,
) -> RunOut:
    run, replayed = service.cancel(run_id, idempotency_key)
    if replayed:
        response.headers["Idempotent-Replay"] = "true"
    return run


def _decided(
    result: DecisionResult,
    services: ServicesDep,
    background: BackgroundTasks,
    response: Response,
    run_id: UUID,
) -> RunOut:
    if result.replayed:
        response.headers["Idempotent-Replay"] = "true"
    if result.advance and services.advancer is not None:
        background.add_task(services.advancer.advance_run, run_id)
    return result.run


# `/batch` is declared before `/{approval_id}` so the literal path is matched first.
@router.post(
    "/{run_id}/authorities/batch",
    response_model=RunOut,
    summary="Decide several authorities at once (Checkpoint 2)",
)
def decide_authorities_batch(
    run_id: UUID,
    body: BatchDecisionIn,
    service: ApprovalServiceDep,
    services: ServicesDep,
    background: BackgroundTasks,
    response: Response,
    idempotency_key: IdempotencyKeyHeader = None,
) -> RunOut:
    result = service.decide(
        run_id,
        body.decisions,
        route=f"POST /runs/{run_id}/authorities/batch",
        idempotency_key=idempotency_key,
    )
    return _decided(result, services, background, response, run_id)


@router.post(
    "/{run_id}/authorities/{approval_id}",
    response_model=RunOut,
    summary="Approve or deny one authority (Checkpoint 2)",
)
def decide_authority(
    run_id: UUID,
    approval_id: UUID,
    body: DecisionIn,
    service: ApprovalServiceDep,
    services: ServicesDep,
    background: BackgroundTasks,
    response: Response,
    idempotency_key: IdempotencyKeyHeader = None,
) -> RunOut:
    """The quote was already verified verbatim against the judgment. The run resumes once every
    approval of the turn is decided; undecided approvals expire to deny."""
    item = BatchItemIn(approval_id=approval_id, decision=body.decision, note=body.note)
    result = service.decide(
        run_id,
        [item],
        route=f"POST /runs/{run_id}/authorities/{approval_id}",
        idempotency_key=idempotency_key,
    )
    return _decided(result, services, background, response, run_id)


@router.get("/{run_id}/note", response_model=ResearchNote, summary="Final note (Checkpoint 3)")
def get_note(
    run_id: UUID,
    service: RunServiceDep,
    format: Literal["json"] = "json",  # noqa: A002  (docx export is not built yet)
) -> ResearchNote:
    """The note with its citation audit: every neutral citation in the answer is VERIFIED
    (opened and approved), PARTIAL (opened, not approved) or UNVERIFIED (never opened)."""
    return service.note(run_id)
