"""Shared app-test helpers. Tests never touch the network; the only external dependency is
a local Postgres (docker compose up -d db, or scripts/test.sh)."""

import os
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from kenya_case_research import LocalCorpus
from kenya_case_research.sources import CaseSource
from kenya_case_research.testing import FakeClient, FakeClock, block_external_network
from pydantic import BaseModel
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import CurrentPrincipal, require_role
from app.core.auth import InvalidToken, Principal, Role
from app.core.config import AppEnv, Settings
from app.db.session import make_session_factory
from app.main import create_app

ROOT = Path(__file__).parents[1]
CORPUS_DIR = ROOT / "engine" / "tests" / "fixtures" / "corpus"
TEST_DB_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://sheria:sheria@localhost:54329/sheria_test"
)

FIRM_A = UUID("00000000-0000-0000-0000-0000000000a1")
FIRM_B = UUID("00000000-0000-0000-0000-0000000000b1")
USER_A = UUID("00000000-0000-0000-0000-0000000000a2")
USER_A2 = UUID("00000000-0000-0000-0000-0000000000a3")  # a colleague in firm A
USER_B = UUID("00000000-0000-0000-0000-0000000000b2")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    block_external_network(monkeypatch)


def claims(
    role: str = "advocate", firm: UUID = FIRM_A, user: UUID = USER_A, **over: Any
) -> dict[str, Any]:
    return {
        "sub": str(user),
        "name": "Test Advocate",
        "role": role,
        "firm_id": str(firm),
        "firm_name": "Synthetic & Co Advocates",
        **over,
    }


class FakeVerifier:
    """Maps opaque test tokens to claims; anything else is invalid."""

    def __init__(self, tokens: dict[str, dict[str, Any]] | None = None) -> None:
        self.tokens = tokens or {}

    def verify(self, token: str) -> dict[str, Any]:
        if token not in self.tokens:
            raise InvalidToken("unknown token")
        return self.tokens[token]


class Echo(BaseModel):
    question: str


def add_test_routes(app: FastAPI) -> None:
    @app.post("/test/echo")
    async def echo(body: Echo, principal: CurrentPrincipal) -> dict[str, int]:
        return {"chars": len(body.question)}

    @app.get("/test/admin-only")
    async def admin_only(
        principal: Annotated[Principal, Depends(require_role(Role.ADMIN))],
    ) -> dict[str, str]:
        return {"ok": "yes"}

    @app.get("/test/boom")
    async def boom() -> None:
        raise RuntimeError("internal detail SENTINEL-INTERNAL must not leak")


def make_app(env: AppEnv = AppEnv.DEV, verifier: FakeVerifier | None = None, **kw: Any) -> FastAPI:
    settings = Settings(app_env=env, log_level="DEBUG", **kw)
    app = create_app(settings, verifier=verifier)
    add_test_routes(app)
    return app


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def dev_token(role: str = "advocate", firm: UUID = FIRM_A, user: UUID = USER_A) -> str:
    return f"dev:{role}:{firm}:{user}"


def auth(role: str = "advocate", firm: UUID = FIRM_A, user: UUID = USER_A) -> dict[str, str]:
    return bearer(dev_token(role, firm, user))


@pytest.fixture
def verifier() -> FakeVerifier:
    return FakeVerifier(
        {
            "adv-a": claims(),
            "admin-a": claims(role="admin"),
            "adv-b": claims(firm=FIRM_B, user=USER_B),
            "bad-role": claims(role="superuser"),
            "no-firm": {k: v for k, v in claims().items() if k != "firm_id"},
        }
    )


@pytest.fixture
def client(verifier: FakeVerifier) -> Iterator[TestClient]:
    with TestClient(make_app(AppEnv.STAGING, verifier), raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def dev_client() -> Iterator[TestClient]:
    with TestClient(make_app(AppEnv.DEV), raise_server_exceptions=False) as c:
        yield c


# --- database ------------------------------------------------------------------------------


@pytest.fixture(scope="session")
def db_engine() -> Iterator[Engine]:
    # A lock bug should fail the test in seconds, not hang the suite.
    engine = create_engine(TEST_DB_URL, connect_args={"options": "-c lock_timeout=10000"})
    try:
        with engine.connect():
            pass
    except OperationalError:
        pytest.fail(
            "Postgres is not reachable. Start it with `docker compose up -d db` or run the "
            "suite through `scripts/test.sh` (set TEST_DATABASE_URL to override).",
            pytrace=False,
        )
    with engine.begin() as c:
        c.execute(text("DROP SCHEMA public CASCADE"))
        c.execute(text("CREATE SCHEMA public"))
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "app" / "db" / "migrations"))
    cfg.set_main_option("sqlalchemy.url", TEST_DB_URL)
    command.upgrade(cfg, "head")
    yield engine
    engine.dispose()


@pytest.fixture
def db(db_engine: Engine) -> Iterator[Engine]:
    yield db_engine
    with db_engine.begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))  # skip audit triggers
        c.execute(
            text(
                "TRUNCATE audit_events, run_events, cases, idempotency_keys, runs, users, firms "
                "RESTART IDENTITY"
            )
        )


def dump_database(engine: Engine) -> str:
    """Every row of every table rendered as text, for 'this must appear nowhere' checks."""
    with engine.connect() as c:
        tables = c.execute(
            text("select table_name from information_schema.tables where table_schema='public'")
        ).scalars()
        return "\n".join(
            row
            for t in list(tables)
            for row in c.execute(text(f'select r::text from "{t}" r')).scalars()
        )


class RecordingSource:
    """Per-firm case source that records which firms asked for one."""

    def __init__(self) -> None:
        self.firms: list[UUID] = []

    def __call__(self, firm_id: UUID) -> CaseSource:
        self.firms.append(firm_id)
        return LocalCorpus(CORPUS_DIR, verbose=False)


@dataclass
class RunEnv:
    client: TestClient
    model: Any
    clock: FakeClock
    sessions: "sessionmaker[Session]"
    app: FastAPI
    source: RecordingSource
    engine: Engine


@pytest.fixture
def make_env(db: Engine) -> Iterator[Callable[..., RunEnv]]:
    stack = ExitStack()

    def make(
        turns: list[Any] | None = None,
        *,
        model: Any = None,
        with_model: bool = True,
        source_for: Callable[[UUID], CaseSource] | None = None,
        judgment_store: Any = None,
        **settings_over: Any,
    ) -> RunEnv:
        fake = model or FakeClient(turns or [])
        clock, source = FakeClock(), RecordingSource()
        sessions = make_session_factory(db)
        settings = Settings(
            app_env=AppEnv.DEV,
            log_level="DEBUG",
            sweep_interval_seconds=0,
            sse_poll_interval_seconds=0.02,
            sse_max_stream_seconds=1,
            **settings_over,
        )
        app = create_app(
            settings,
            session_factory=sessions,
            model_client=fake if with_model else None,
            source_for=source_for or source,
            clock=clock,
            judgment_store=judgment_store,
        )
        client = stack.enter_context(TestClient(app, raise_server_exceptions=False))
        return RunEnv(client, fake, clock, sessions, app, source, db)

    yield make
    stack.close()
