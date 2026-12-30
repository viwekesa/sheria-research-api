from fastapi import APIRouter

from app.api.deps import CurrentPrincipal
from app.schemas.common import ProblemDetails
from app.schemas.me import FirmOut, MeResponse

router = APIRouter(
    tags=["meta"], responses={401: {"model": ProblemDetails}, 403: {"model": ProblemDetails}}
)


@router.get("/me", response_model=MeResponse, summary="The authenticated principal")
async def me(principal: CurrentPrincipal) -> MeResponse:
    return MeResponse(
        id=principal.user_id,
        name=principal.name,
        role=principal.role,
        firm=FirmOut(id=principal.firm_id, name=principal.firm_name),
    )
