from typing import Literal

from pydantic import BaseModel, Field


class ValidationIssue(BaseModel):
    loc: list[str | int]
    msg: str
    type: str


class ProblemDetails(BaseModel):
    """RFC 7807 problem details (`application/problem+json`)."""

    type: str = Field(description="Stable machine-readable error code, e.g. `auth.forbidden`")
    title: str
    status: int
    detail: str | None = None
    instance: str | None = None
    errors: list[ValidationIssue] | None = Field(
        default=None, description="Present for `request.validation`; never echoes input values."
    )


class HealthResponse(BaseModel):
    status: Literal["ok"]
