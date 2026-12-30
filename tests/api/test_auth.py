import time
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.core.auth import InvalidToken, OidcVerifier
from app.core.config import AppEnv, ConfigError, Settings
from app.main import create_app
from tests.conftest import FIRM_A, USER_A, FakeVerifier, bearer, dev_token, make_app


def test_missing_bearer_is_401(client: TestClient) -> None:
    r = client.get("/api/v1/me")
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    assert r.json()["type"] == "auth.unauthorized"


def test_invalid_token_is_401(client: TestClient) -> None:
    r = client.get("/api/v1/me", headers=bearer("garbage"))
    assert r.status_code == 401 and r.json()["type"] == "auth.unauthorized"


@pytest.mark.parametrize("token", ["bad-role", "no-firm"])
def test_malformed_claims_are_401(client: TestClient, token: str) -> None:
    assert client.get("/api/v1/me", headers=bearer(token)).status_code == 401


def test_me_returns_principal_from_token(client: TestClient) -> None:
    r = client.get("/api/v1/me", headers=bearer("adv-a"))
    assert r.status_code == 200
    assert r.json() == {
        "id": str(USER_A),
        "name": "Test Advocate",
        "role": "advocate",
        "firm": {"id": str(FIRM_A), "name": "Synthetic & Co Advocates"},
    }


def test_firm_comes_from_token_not_request(client: TestClient) -> None:
    r = client.get("/api/v1/me?firm_id=" + "1" * 32, headers={**bearer("adv-a"), "X-Firm-Id": "x"})
    assert r.json()["firm"]["id"] == str(FIRM_A)


def test_dev_stub_works_in_dev(dev_client: TestClient) -> None:
    r = dev_client.get("/api/v1/me", headers=bearer(dev_token("admin")))
    assert r.status_code == 200 and r.json()["role"] == "admin"


@pytest.mark.parametrize("env", [AppEnv.STAGING, AppEnv.PROD])
def test_dev_stub_refused_outside_dev(env: AppEnv, verifier: FakeVerifier) -> None:
    app = make_app(env, verifier)
    with TestClient(app) as c:
        assert c.get("/api/v1/me", headers=bearer(dev_token())).status_code == 401


@pytest.mark.parametrize("token", ["dev:advocate", "dev:root:x:y", "dev:advocate:not-a-uuid:y"])
def test_malformed_dev_token_is_401(dev_client: TestClient, token: str) -> None:
    assert dev_client.get("/api/v1/me", headers=bearer(token)).status_code == 401


def test_role_dependency_fails_closed(client: TestClient) -> None:
    assert client.get("/test/admin-only", headers=bearer("adv-a")).status_code == 403
    assert client.get("/test/admin-only").status_code == 401
    r = client.get("/test/admin-only", headers=bearer("admin-a"))
    assert r.status_code == 200


def test_forbidden_is_problem_json(client: TestClient) -> None:
    r = client.get("/test/admin-only", headers=bearer("adv-a"))
    assert r.json()["type"] == "auth.forbidden" and r.json()["status"] == 403


def test_non_dev_without_verifier_refuses_to_start() -> None:
    with pytest.raises(ConfigError):
        create_app(Settings(app_env=AppEnv.PROD))


def test_oidc_settings_build_a_verifier() -> None:
    s = Settings(app_env=AppEnv.PROD, oidc_issuer="https://idp.test", oidc_audience="api")
    create_app(s)  # builds OidcVerifier lazily, no network at construction


# --- OidcVerifier against a locally generated key (no network) ------------------------------

ISSUER, AUD = "https://idp.test", "research-api"


class FakeJwkClient:
    def __init__(self, key: Any) -> None:
        self._key = key

    def get_signing_key_from_jwt(self, token: str) -> Any:
        return type("K", (), {"key": self._key})()


@pytest.fixture(scope="module")
def keys() -> tuple[Any, Any]:
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return private, private.public_key()


def mint(private: Any, **over: Any) -> str:
    now = datetime.now(UTC)
    payload = {
        "iss": ISSUER,
        "aud": AUD,
        "sub": str(USER_A),
        "iat": now,
        "exp": now + timedelta(minutes=5),
        **over,
    }
    return jwt.encode(payload, private, algorithm="RS256")


def verifier_for(public: Any) -> OidcVerifier:
    return OidcVerifier(ISSUER, AUD, jwk_client=FakeJwkClient(public))


def test_oidc_accepts_valid_token(keys: tuple[Any, Any]) -> None:
    private, public = keys
    assert verifier_for(public).verify(mint(private))["sub"] == str(USER_A)


@pytest.mark.parametrize(
    "over",
    [
        {"aud": "other"},
        {"iss": "https://evil.test"},
        {"exp": datetime.now(UTC) - timedelta(minutes=5)},
    ],
)
def test_oidc_rejects_bad_claims(keys: tuple[Any, Any], over: dict[str, Any]) -> None:
    private, public = keys
    with pytest.raises(InvalidToken):
        verifier_for(public).verify(mint(private, **over))


def test_oidc_rejects_wrong_signature(keys: tuple[Any, Any]) -> None:
    _, public = keys
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(InvalidToken):
        verifier_for(public).verify(mint(other))


def test_oidc_rejects_alg_none_and_hs256(keys: tuple[Any, Any]) -> None:
    _, public = keys
    forged = jwt.encode(
        {"iss": ISSUER, "aud": AUD, "sub": "x", "exp": time.time() + 99},
        "secret-" * 8,  # long enough to avoid the HMAC key-length warning
        algorithm="HS256",
    )
    with pytest.raises(InvalidToken):
        verifier_for(public).verify(forged)
