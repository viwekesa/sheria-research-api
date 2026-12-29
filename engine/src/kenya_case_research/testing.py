"""Test doubles shared by the engine and app test suites. No network, no real model."""

import copy
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from .ports import AuditEvent, ModelResponse


def tool_use(id: str, name: str, **inp: Any) -> dict[str, Any]:
    return {"type": "tool_use", "id": id, "name": name, "input": inp}


def text(t: str) -> dict[str, Any]:
    return {"type": "text", "text": t}


def response(stop: str, *blocks: dict[str, Any]) -> ModelResponse:
    return ModelResponse(stop_reason=stop, content=list(blocks))


class FakeClient:
    """Stands in for the model: replays scripted responses and records every call."""

    def __init__(self, turns: list[ModelResponse]) -> None:
        self._turns = iter(turns)
        self.calls: list[list[dict[str, Any]]] = []

    def create(
        self, *, system: str, tools: list[dict[str, Any]], messages: list[dict[str, Any]]
    ) -> ModelResponse:
        self.calls.append(copy.deepcopy(messages))
        return next(self._turns)


class FakeClock:
    def __init__(self) -> None:
        self.t = datetime(2026, 1, 1, tzinfo=UTC)

    def now(self) -> datetime:
        return self.t

    def advance(self, delta: timedelta) -> None:
        self.t += delta


class CollectingAudit:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def emit(self, event: AuditEvent) -> None:
        self.events.append(event)

    @property
    def names(self) -> list[str]:
        return [e.event for e in self.events]


def scripted_input(*answers: str) -> Callable[[str], str]:
    it = iter(answers)

    def ask(_prompt: str = "") -> str:
        return next(it)

    return ask


def block_external_network(monkeypatch: Any) -> None:
    """Make any non-loopback socket connection raise, so tests cannot reach the network.
    (libpq, used for the local test database, does not go through Python sockets.)"""
    import socket

    real_connect = socket.socket.connect

    def guarded(self: socket.socket, address: Any) -> None:
        if self.family in (socket.AF_INET, socket.AF_INET6):
            host = str(address[0])
            if host not in {"127.0.0.1", "::1", "localhost"} and not host.startswith("::ffff:127."):
                raise RuntimeError(f"tests must not use the network (tried {host})")
        real_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", guarded)
