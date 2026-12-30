"""Auth dependencies. Handlers are async so the contextvars bound here (firm_id, user_id,
role) are visible to the request-log middleware after the response."""

from collections.abc import Awaitable, Callable, Iterator
from typing import Annotated

import structlog
from fastapi import Depends, Header, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from kenya_case_research.logs import get_logger
from sqlalchemy.orm import Session

from app.core.auth import Authenticator, InvalidToken, Principal, Role
from app.core.errors import ProblemError
from app.db.runs import ensure_principal
from app.services.approvals import ApprovalService
from app.services.container import Services
from app.services.runs import RunService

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


AdvocatePrincipal = Annotated[Principal, Depends(require_role(Role.ADVOCATE))]


def get_services(request: Request) -> Services:
    services: Services = request.app.state.services
    return services


ServicesDep = Annotated[Services, Depends(get_services)]


def get_session(services: ServicesDep) -> Iterator[Session]:
    """One session per request. Services commit explicitly; anything uncommitted is rolled
    back when the session closes."""
    if services.sessions is None:
        raise ProblemError("db.not_configured", "The database is not configured", 503)
    with services.sessions() as session:
        yield session


SessionDep = Annotated[Session, Depends(get_session)]


AdminPrincipal = Annotated[Principal, Depends(require_role(Role.ADMIN))]
CompliancePrincipal = Annotated[Principal, Depends(require_role(Role.COMPLIANCE))]


def _provision(principal: Principal, session: Session) -> Principal:
    """Provision the firm and user on first sight; refuse a user id bound to another firm."""
    ok = ensure_principal(
        session,
        firm_id=principal.firm_id,
        firm_name=principal.firm_name,
        user_id=principal.user_id,
        user_name=principal.name,
        role=principal.role.value,
    )
    session.commit()  # provisioning is idempotent and must survive read-only requests
    if not ok:  # the user id is already bound to another firm: fail closed
        log.warning("principal_firm_mismatch")
        raise ProblemError("auth.forbidden", "Forbidden", 403)
    return principal


def get_provisioned_principal(principal: AdvocatePrincipal, session: SessionDep) -> Principal:
    return _provision(principal, session)


def get_provisioned_admin(principal: AdminPrincipal, session: SessionDep) -> Principal:
    return _provision(principal, session)


ProvisionedPrincipal = Annotated[Principal, Depends(get_provisioned_principal)]
ProvisionedAdmin = Annotated[Principal, Depends(get_provisioned_admin)]


def get_run_service(
    principal: ProvisionedPrincipal, session: SessionDep, services: ServicesDep
) -> RunService:
    return RunService(
        session,
        principal,
        clock=services.clock,
        source_for=services.source_for,
        cfg=services.service_cfg,
    )


def get_approval_service(
    principal: ProvisionedPrincipal, session: SessionDep, services: ServicesDep
) -> ApprovalService:
    return ApprovalService(session, principal, clock=services.clock, source_for=services.source_for)


RunServiceDep = Annotated[RunService, Depends(get_run_service)]
ApprovalServiceDep = Annotated[ApprovalService, Depends(get_approval_service)]
IdempotencyKeyHeader = Annotated[
    str | None, Header(alias="Idempotency-Key", min_length=1, max_length=200, pattern=r"^[\w.:-]+$")
]
