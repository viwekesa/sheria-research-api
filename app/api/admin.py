"""Admin endpoints. Judgments enter the system only here, from files the firm lawfully holds."""

from typing import Annotated

from fastapi import APIRouter, Depends, UploadFile
from fastapi.concurrency import run_in_threadpool

from app.api.deps import ProvisionedAdmin, ServicesDep, SessionDep
from app.core.errors import ProblemError
from app.schemas.admin import CorpusStats, IngestReport
from app.schemas.common import ProblemDetails
from app.services.corpus_admin import CorpusAdminService, Upload

router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    responses={401: {"model": ProblemDetails}, 403: {"model": ProblemDetails}},
)


def get_corpus_admin(
    principal: ProvisionedAdmin, session: SessionDep, services: ServicesDep
) -> CorpusAdminService:
    if services.judgments is None:
        raise ProblemError("db.not_configured", "The judgment store is not configured", 503)
    return CorpusAdminService(
        session,
        principal,
        store=services.judgments,
        clock=services.clock,
        limits=services.upload_limits,
    )


CorpusAdminDep = Annotated[CorpusAdminService, Depends(get_corpus_admin)]


@router.post(
    "/corpus",
    response_model=IngestReport,
    summary="Upload judgments (.txt)",
    responses={422: {"model": ProblemDetails}},
)
async def upload_corpus(
    files: list[UploadFile], service: CorpusAdminDep, services: ServicesDep
) -> IngestReport:
    """Multipart upload of `.txt` judgments, each with a neutral citation (for example
    `[2021] KECA 100 (KLR)`) in its first 3,000 characters or elsewhere. Every file gets its
    own result: `ingested`, `skipped_no_citation`, `duplicate` or `rejected` (with a reason).
    The corpus is the firm's own; nothing is fetched from any website."""
    limit = services.upload_limits.max_bytes + 1  # one extra byte shows a file is too large
    uploads = [Upload(f.filename or "unnamed", await f.read(limit)) for f in files]
    return await run_in_threadpool(service.ingest, uploads)


@router.get("/corpus/stats", response_model=CorpusStats, summary="What the firm's corpus holds")
def corpus_stats(service: CorpusAdminDep) -> CorpusStats:
    return service.stats()
