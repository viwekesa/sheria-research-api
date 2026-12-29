from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from kenya_case_research import LocalCorpus

FIXTURES = Path(__file__).parent / "fixtures" / "corpus"


@pytest.fixture(autouse=True)
def _isolated_audit(tmp_path, monkeypatch):
    monkeypatch.setenv("KCR_AUDIT_FILE", str(tmp_path / "audit.jsonl"))


@pytest.fixture
def corpus():
    return LocalCorpus(FIXTURES, verbose=False)


def tool_use(id, name, **inp):
    return NS(type="tool_use", id=id, name=name, input=inp)


def text(t):
    return NS(type="text", text=t)


def response(stop, *blocks):
    return NS(stop_reason=stop, content=list(blocks))


class FakeClient:
    """Stands in for anthropic.Anthropic: replays scripted responses."""

    def __init__(self, turns):
        self._turns = iter(turns)
        self.messages = self

    def create(self, **kwargs):
        return next(self._turns)


def scripted_input(*answers):
    it = iter(answers)
    return lambda _prompt="": next(it)
