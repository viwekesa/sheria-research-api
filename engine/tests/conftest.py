import copy
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from kenya_case_research import LocalCorpus
from kenya_case_research.ports import AuditEvent, ModelResponse

FIXTURES = Path(__file__).parent / "fixtures" / "corpus"


@pytest.fixture(autouse=True)
def _isolated_audit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KCR_AUDIT_FILE", str(tmp_path / "audit.jsonl"))


@pytest.fixture
def corpus() -> LocalCorpus:
    return LocalCorpus(FIXTURES, verbose=False)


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
    return lambda _prompt="": next(it)
