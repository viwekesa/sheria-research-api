from fastapi import APIRouter

from app.schemas.common import HealthResponse

router = APIRouter(tags=["meta"])


@router.get("/health", response_model=HealthResponse, summary="Liveness (no auth)")
async def health() -> HealthResponse:
    return HealthResponse(status="ok")
