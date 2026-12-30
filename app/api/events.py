"""Server-sent events for a run. The stream only reads stored `run_events`; it never drives
the run. Auth is the usual bearer header (use a fetch-based SSE client, not `EventSource`)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from app.api.deps import AdvocatePrincipal, ServicesDep
from app.core.errors import ProblemError
from app.schemas.common import ProblemDetails
from app.services.events import stream_events

router = APIRouter(
    prefix="/runs",
    tags=["runs"],
    responses={401: {"model": ProblemDetails}, 403: {"model": ProblemDetails}},
)
MAX_EVENT_ID = 2**63 - 1


def parse_last_event_id(value: str | None) -> int:
    if value is None or value == "":
        return 0
    if not value.isascii() or not value.isdigit() or int(value) > MAX_EVENT_ID:
        raise ProblemError("request.invalid_cursor", "Invalid Last-Event-ID", 422)
    return int(value)


@router.get(
    "/{run_id}/events",
    summary="Follow a run (SSE)",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "A `text/event-stream`. Events: `run.status`, `run.progress`, "
            "`approval.requested`, `approval.resolved`, `run.completed`, `run.failed`. The "
            "`id` is the resume point for `Last-Event-ID`. The stream closes after the run's "
            "last event or after a server-side time limit; reconnect to continue.",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        },
        404: {"model": ProblemDetails},
    },
)
async def run_events(
    run_id: UUID,
    request: Request,
    principal: AdvocatePrincipal,
    services: ServicesDep,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    after = parse_last_event_id(last_event_id)
    reader = services.events
    if reader is None:
        raise ProblemError("db.not_configured", "The database is not configured", 503)
    if not await run_in_threadpool(reader.owns, principal.firm_id, principal.user_id, run_id):
        raise ProblemError("run.not_found", "Run not found", 404)
    return StreamingResponse(
        stream_events(
            reader, principal.firm_id, run_id, after, services.stream_cfg, request.is_disconnected
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
