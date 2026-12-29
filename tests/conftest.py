"""Shared app-test helpers. Tests never touch the network."""

from collections.abc import Iterator
from typing import Annotated, Any
from uuid import UUID

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.api.deps import CurrentPrincipal, require_role
from app.core.auth import InvalidToken, Principal, Role
from app.core.config import AppEnv, Settings
from app.main import create_app

FIRM_A = UUID("00000000-0000-0000-0000-0000000000a1")
FIRM_B = UUID("00000000-0000-0000-0000-0000000000b1")
USER_A = UUID("00000000-0000-0000-0000-0000000000a2")
USER_B = UUID("00000000-0000-0000-0000-0000000000b2")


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
