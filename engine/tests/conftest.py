from pathlib import Path

import pytest
from kenya_case_research import LocalCorpus
from kenya_case_research.testing import (  # noqa: F401  (re-exported for the tests)
    CollectingAudit,
    FakeClient,
    FakeClock,
    block_external_network,
    response,
    scripted_input,
    text,
    tool_use,
)

FIXTURES = Path(__file__).parent / "fixtures" / "corpus"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    block_external_network(monkeypatch)


@pytest.fixture(autouse=True)
def _isolated_audit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KCR_AUDIT_FILE", str(tmp_path / "audit.jsonl"))


@pytest.fixture
def corpus() -> LocalCorpus:
    return LocalCorpus(FIXTURES, verbose=False)
