"""Run endpoints (Checkpoint 1). Routers validate and delegate; no business logic here."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Query, Response
from kenya_case_research.state import RunStatus

from app.api.deps import IdempotencyKeyHeader, RunServiceDep, ServicesDep
from app.schemas.common import ProblemDetails
from app.schemas.runs import CreateRunIn, OutboundIn, RunOut, RunPage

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
