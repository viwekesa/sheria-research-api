"""Configuration from environment variables only. No secrets live in the repo."""

from enum import StrEnum
from typing import Annotated

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class AppEnv(StrEnum):
    DEV = "dev"
    STAGING = "staging"
    PROD = "prod"


class ConfigError(Exception):
    """The service is misconfigured and must not start."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    # Fail closed: an unset APP_ENV means prod, so the dev auth stub stays off.
    app_env: AppEnv = AppEnv.PROD
    api_prefix: str = "/api/v1"

    oidc_issuer: str | None = None
    oidc_audience: str | None = None
    oidc_jwks_url: str | None = None  # default: {issuer}/.well-known/jwks.json

    cors_origins: Annotated[list[str], NoDecode] = []

    database_url: str | None = None
    anthropic_api_key: SecretStr | None = None
    outbound_ttl_minutes: int = 1440  # an unconfirmed question expires (to deny) after this
    approval_ttl_minutes: int = 1440  # an undecided authority approval expires to deny
    sweep_interval_seconds: int = 30  # expire overdue approvals, resume stranded runs (0 = off)

    judgment_store_dir: str = "./var/judgments"  # local-disk JudgmentStore (dev / single host)
    max_upload_files: int = 50  # per POST /admin/corpus
    max_upload_bytes: int = 5_000_000  # per judgment file
    sse_poll_interval_seconds: float = 1.0  # how often a stream checks for new run events
    sse_max_stream_seconds: int = (
        900  # a stream ends after this; clients reconnect with Last-Event-ID
    )

    log_level: str = "INFO"
    json_logs: bool | None = None  # default: JSON everywhere except dev

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, v: object) -> object:
        if isinstance(v, str):
            return [o.strip() for o in v.split(",") if o.strip()]
        return v

    @property
    def dev_auth_enabled(self) -> bool:
        return self.app_env is AppEnv.DEV

    @property
    def use_json_logs(self) -> bool:
        return self.json_logs if self.json_logs is not None else not self.dev_auth_enabled
