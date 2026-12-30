"""Interfaces the engine depends on. The web app supplies real implementations."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import UUID

from .state import RunState


@dataclass(frozen=True)
class ModelResponse:
    stop_reason: str
    content: list[dict[str, Any]]  # plain dict blocks, kept verbatim for the next turn


class ModelClient(Protocol):
    def create(
        self, *, system: str, tools: list[dict[str, Any]], messages: list[dict[str, Any]]
    ) -> ModelResponse: ...


@dataclass(frozen=True)
class AuditEvent:
    """Never put raw question text or judgment bodies in `detail`."""

    event: str
    detail: dict[str, Any] = field(default_factory=dict)
    actor: str = "system"


class AuditSink(Protocol):
    def emit(self, event: AuditEvent) -> None: ...


class StateStore(Protocol):
    def load(self, run_id: UUID) -> RunState: ...

    def save(self, run_id: UUID, state: RunState, expected_version: int) -> int:
        """Persist with optimistic locking; returns the new version."""
        ...


class Clock(Protocol):
    def now(self) -> datetime: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)
