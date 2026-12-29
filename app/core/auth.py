"""Authentication: OIDC bearer JWTs, plus a dev stub that exists only when APP_ENV=dev.

Until the users/firms tables land (slice 3) the principal is built from token claims:
`sub`, `name`, `role`, `firm_id`, `firm_name`. The firm always comes from the token,
never from the request.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol
from uuid import UUID

import jwt

from .config import ConfigError, Settings


class Role(StrEnum):
    ADVOCATE = "advocate"
    ADMIN = "admin"
    COMPLIANCE = "compliance"


class InvalidToken(Exception):
    """Reason is for logs only and never contains the token."""


@dataclass(frozen=True)
class Principal:
    user_id: UUID
    firm_id: UUID
    role: Role
    name: str
    firm_name: str


class TokenVerifier(Protocol):
    def verify(self, token: str) -> dict[str, Any]: ...


class JwkClient(Protocol):
    def get_signing_key_from_jwt(self, token: str) -> Any: ...


class OidcVerifier:
    """Validates signature, issuer, audience and expiry. Asymmetric algorithms only."""

    ALGORITHMS = ["RS256", "RS384", "RS512", "ES256", "ES384"]

    def __init__(
        self,
        issuer: str,
        audience: str,
        jwks_url: str | None = None,
        jwk_client: JwkClient | None = None,
    ) -> None:
        self._issuer, self._audience = issuer, audience
        self._jwks = jwk_client or jwt.PyJWKClient(
            jwks_url or f"{issuer.rstrip('/')}/.well-known/jwks.json", cache_keys=True
        )

    def verify(self, token: str) -> dict[str, Any]:
        try:
            key = self._jwks.get_signing_key_from_jwt(token).key
            claims: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=self.ALGORITHMS,
                audience=self._audience,
                issuer=self._issuer,
                options={"require": ["exp", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError as e:
            raise InvalidToken(type(e).__name__) from e
        return claims


def principal_from_claims(claims: dict[str, Any]) -> Principal:
    try:
        return Principal(
            user_id=UUID(str(claims["sub"])),
            firm_id=UUID(str(claims["firm_id"])),
            role=Role(claims["role"]),
            name=str(claims["name"]),
            firm_name=str(claims["firm_name"]),
        )
    except (KeyError, ValueError, TypeError) as e:
        raise InvalidToken(f"bad claims: {type(e).__name__}") from e


DEV_PREFIX = "dev:"


class Authenticator:
    def __init__(self, verifier: TokenVerifier | None, *, dev_enabled: bool) -> None:
        self._verifier = verifier
        self._dev = dev_enabled

    def authenticate(self, token: str) -> Principal:
        if token.startswith(DEV_PREFIX):
            if not self._dev:
                raise InvalidToken("dev token not accepted")
            return self._dev_principal(token)
        if self._verifier is None:
            raise InvalidToken("no verifier configured")
        return principal_from_claims(self._verifier.verify(token))

    @staticmethod
    def _dev_principal(token: str) -> Principal:
        """DEV ONLY. Token format: dev:<role>:<firm uuid>:<user uuid>"""
        try:
            _, role, firm, user = token.split(":")
            return Principal(UUID(user), UUID(firm), Role(role), "Dev User", "Dev Firm")
        except ValueError as e:
            raise InvalidToken("bad dev token") from e


def build_authenticator(settings: Settings, verifier: TokenVerifier | None) -> Authenticator:
    if verifier is None and settings.oidc_issuer and settings.oidc_audience:
        verifier = OidcVerifier(
            settings.oidc_issuer, settings.oidc_audience, settings.oidc_jwks_url
        )
    if verifier is None and not settings.dev_auth_enabled:
        raise ConfigError("OIDC_ISSUER and OIDC_AUDIENCE are required unless APP_ENV=dev")
    return Authenticator(verifier, dev_enabled=settings.dev_auth_enabled)
