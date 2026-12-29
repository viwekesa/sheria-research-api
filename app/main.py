"""FastAPI app factory. Routers hold no business logic; auth is a dependency."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
from kenya_case_research.logs import get_logger

from app.api import health, me
from app.core.auth import TokenVerifier, build_authenticator
from app.core.config import Settings
from app.core.errors import PROBLEM_JSON, register_error_handlers
from app.core.logging import setup_logging
from app.core.middleware import RequestLogMiddleware
from app.schemas.common import ProblemDetails

log = get_logger(__name__)
TITLE, VERSION = "Kenya Legal Research API", "0.1.0"
_PROBLEM_REF = {"$ref": "#/components/schemas/ProblemDetails"}


def _problem_openapi(app: FastAPI) -> dict[str, Any]:
    """Document every error as problem+json and drop FastAPI's default 422 schemas."""
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(title=TITLE, version=VERSION, routes=app.routes)
    for path in schema["paths"].values():
        for op in path.values():
            for code, resp in op.get("responses", {}).items():
                if code.isdigit() and int(code) >= 400:
                    content = resp.setdefault("content", {})
                    content.pop("application/json", None)
                    content[PROBLEM_JSON] = {"schema": _PROBLEM_REF}
    schemas = schema.get("components", {}).get("schemas", {})
    for name in ("HTTPValidationError", "ValidationError"):
        schemas.pop(name, None)
    app.openapi_schema = schema
    return schema


def create_app(
    settings: Settings | None = None, *, verifier: TokenVerifier | None = None
) -> FastAPI:
    settings = settings or Settings()
    setup_logging(settings)
    authenticator = build_authenticator(settings, verifier)  # raises ConfigError: fail closed

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        setup_logging(settings)  # uvicorn reconfigures logging before startup
        log.info(
            "app_started",
            env=settings.app_env.value,
            dev_auth=settings.dev_auth_enabled,
            oidc_configured=bool(settings.oidc_issuer),
        )
        yield
        log.info("app_stopped")

    in_dev = settings.dev_auth_enabled
    app = FastAPI(
        title=TITLE,
        version=VERSION,
        lifespan=lifespan,
        docs_url="/docs" if in_dev else None,
        redoc_url=None,
        openapi_url="/openapi.json" if in_dev else None,
        responses={500: {"model": ProblemDetails}},
    )
    app.state.authenticator = authenticator
    register_error_handlers(app)
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_methods=["GET", "POST"],
            allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "Last-Event-ID"],
            expose_headers=["X-Request-ID"],
        )
    app.add_middleware(RequestLogMiddleware)  # outermost app middleware
    for router in (health.router, me.router):
        app.include_router(router, prefix=settings.api_prefix)
    app.openapi = lambda: _problem_openapi(app)  # type: ignore[method-assign]
    log.debug("app_created", routes=len(app.routes))
    return app


_default_app: FastAPI | None = None


def __getattr__(name: str) -> FastAPI:
    """Lazy `app` so `uvicorn app.main:app` works without building an app at import time
    (tests and the OpenAPI export import this module with their own settings)."""
    global _default_app
    if name != "app":
        raise AttributeError(name)
    _default_app = _default_app or create_app()
    return _default_app
