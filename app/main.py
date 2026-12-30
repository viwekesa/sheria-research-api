"""FastAPI app factory. Routers hold no business logic; auth is a dependency."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
from kenya_case_research.anthropic_client import AnthropicModelClient
from kenya_case_research.logs import get_logger
from kenya_case_research.machine import RunConfig
from kenya_case_research.ports import Clock, ModelClient, SystemClock
from sqlalchemy.orm import Session, sessionmaker

from app.api import admin, audit, cases, events, health, me, runs
from app.core.auth import TokenVerifier, build_authenticator
from app.core.config import Settings
from app.core.errors import PROBLEM_JSON, register_error_handlers
from app.core.logging import setup_logging
from app.core.middleware import RequestLogMiddleware
from app.db.session import make_engine, make_session_factory
from app.schemas.common import ProblemDetails
from app.services.advancer import RunAdvancer
from app.services.container import Services
from app.services.corpus import CorpusCatalog, EmptyCorpus, JudgmentStore, LocalJudgmentStore
from app.services.corpus_admin import UploadLimits
from app.services.events import RunEventReader, StreamConfig
from app.services.runs import ServiceConfig
from app.services.sweeper import Sweeper
from app.services.views import SourceFactory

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


async def _sweep_forever(sweeper: Sweeper, interval: int) -> None:
    """Expire overdue approvals (to deny) and resume stranded runs, starting at boot."""
    while True:
        try:
            await run_in_threadpool(sweeper.run_once)
        except Exception:
            log.error("sweep_failed", exc_info=True)
        await asyncio.sleep(interval)


def _default_source(_firm_id: UUID) -> EmptyCorpus:
    return EmptyCorpus()


def _build_model(settings: Settings) -> ModelClient | None:
    if settings.anthropic_api_key is None:
        return None
    import anthropic

    client = anthropic.Anthropic(api_key=settings.anthropic_api_key.get_secret_value())
    return AnthropicModelClient(client=client)


def build_services(
    settings: Settings,
    *,
    session_factory: "sessionmaker[Session] | None",
    model_client: ModelClient | None,
    source_for: SourceFactory | None,
    clock: Clock | None,
    judgment_store: JudgmentStore | None = None,
) -> Services:
    clock = clock or SystemClock()
    engine = None
    if session_factory is None and settings.database_url:
        engine = make_engine(settings.database_url)
        session_factory = make_session_factory(engine)
    if session_factory is not None and judgment_store is None:
        judgment_store = LocalJudgmentStore(Path(settings.judgment_store_dir))
    if source_for is None:
        source_for = _default_source
        if session_factory is not None and judgment_store is not None:
            source_for = CorpusCatalog(session_factory, judgment_store).source_for
    model = model_client or _build_model(settings)
    advancer = None
    sweeper = None
    if session_factory is not None and model is not None:
        cfg = RunConfig(approval_ttl=timedelta(minutes=settings.approval_ttl_minutes))
        advancer = RunAdvancer(session_factory, model, source_for, clock, cfg)
    if session_factory is not None:
        sweeper = Sweeper(session_factory, clock, advancer, source_for)
    return Services(
        sessions=session_factory,
        clock=clock,
        source_for=source_for,
        model=model,
        advancer=advancer,
        sweeper=sweeper,
        service_cfg=ServiceConfig(
            outbound_ttl=timedelta(minutes=settings.outbound_ttl_minutes),
            model_available=advancer is not None,
        ),
        stream_cfg=StreamConfig(
            poll_seconds=settings.sse_poll_interval_seconds,
            max_seconds=settings.sse_max_stream_seconds,
        ),
        upload_limits=UploadLimits(settings.max_upload_files, settings.max_upload_bytes),
        events=RunEventReader(session_factory) if session_factory is not None else None,
        judgments=judgment_store,
        engine=engine,
    )


def create_app(
    settings: Settings | None = None,
    *,
    verifier: TokenVerifier | None = None,
    session_factory: "sessionmaker[Session] | None" = None,
    model_client: ModelClient | None = None,
    source_for: SourceFactory | None = None,
    clock: Clock | None = None,
    judgment_store: JudgmentStore | None = None,
) -> FastAPI:
    """Collaborators are injected so tests never touch the network or a real model."""
    settings = settings or Settings()
    setup_logging(settings)
    authenticator = build_authenticator(settings, verifier)  # raises ConfigError: fail closed
    services = build_services(
        settings,
        session_factory=session_factory,
        model_client=model_client,
        source_for=source_for,
        clock=clock,
        judgment_store=judgment_store,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        setup_logging(settings)  # uvicorn reconfigures logging before startup
        log.info(
            "app_started",
            env=settings.app_env.value,
            dev_auth=settings.dev_auth_enabled,
            oidc_configured=bool(settings.oidc_issuer),
            database=services.sessions is not None,
            model=services.model is not None,
        )
        sweeping = None
        if services.sweeper is not None and settings.sweep_interval_seconds > 0:
            sweeping = asyncio.create_task(
                _sweep_forever(services.sweeper, settings.sweep_interval_seconds)
            )
        yield
        if sweeping is not None:
            sweeping.cancel()
            with suppress(asyncio.CancelledError):
                await sweeping
        if services.engine is not None:
            services.engine.dispose()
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
    app.state.services = services
    register_error_handlers(app)
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_methods=["GET", "POST"],
            allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "Last-Event-ID"],
            expose_headers=["X-Request-ID", "Idempotent-Replay"],
        )
    app.add_middleware(RequestLogMiddleware)  # outermost app middleware
    for router in (
        health.router,
        me.router,
        runs.router,
        events.router,
        cases.router,
        admin.router,
        audit.router,
    ):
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
