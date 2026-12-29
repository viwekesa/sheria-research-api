"""Auth dependencies. Handlers are async so the contextvars bound here (firm_id, user_id,
role) are visible to the request-log middleware after the response."""

from collections.abc import Awaitable, Callable
from typing import Annotated

import structlog
from fastapi import Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from kenya_case_research.logs import get_logger

from app.core.auth import Authenticator, InvalidToken, Principal, Role
from app.core.errors import ProblemError

log = get_logger(__name__)
bearer_scheme = HTTPBearer(auto_error=False, bearerFormat="JWT", description="OIDC bearer JWT")


def _unauthorized() -> ProblemError:
    return ProblemError(
        "auth.unauthorized",
        "Authentication required",
        401,
        "Provide a valid bearer token.",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_principal(
    request: Request,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> Principal:
    if creds is None:
        log.warning("auth_failed", reason="missing_bearer")
        raise _unauthorized()
    authenticator: Authenticator = request.app.state.authenticator
    try:
        principal = await run_in_threadpool(authenticator.authenticate, creds.credentials)
    except InvalidToken as e:
        log.warning("auth_failed", reason=str(e))  # never the token itself
        raise _unauthorized() from e
    structlog.contextvars.bind_contextvars(
        firm_id=str(principal.firm_id), user_id=str(principal.user_id), role=principal.role.value
    )
    return principal


CurrentPrincipal = Annotated[Principal, Depends(get_principal)]


def require_role(*roles: Role) -> Callable[..., Awaitable[Principal]]:
    """Deny unless the principal has one of `roles`. No roles given means deny everyone."""

    async def dependency(principal: CurrentPrincipal) -> Principal:
        if principal.role not in roles:
            log.warning("forbidden", role=principal.role.value, required=[r.value for r in roles])
            raise ProblemError(
                "auth.forbidden", "Forbidden", 403, "Your role may not perform this action."
            )
        return principal

    return dependency
