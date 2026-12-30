import json
from datetime import timedelta
from typing import Any

import pytest
from conftest import CollectingAudit, FakeClock, tool_use
from kenya_case_research import LocalCorpus
from kenya_case_research.state import RunState
from kenya_case_research.tools import NeedsApproval, Result, ToolExecutor

QUOTE = "A director is not personally liable for the debts of the company"
CITE = "[2021] KECA 100 (KLR)"


@pytest.fixture
def ex(corpus: LocalCorpus) -> ToolExecutor:
    return ToolExecutor(corpus, CollectingAudit(), FakeClock(), approval_ttl=timedelta(hours=1))


def state(turn: int = 2) -> RunState:
    from kenya_case_research.machine import start

    s = start("q")
    s.turn = turn
    return s


def result(outcome: Any) -> dict[str, Any]:
    assert isinstance(outcome, Result)
    return outcome.content


def save_args(**over: Any) -> dict[str, Any]:
    return {"citation": CITE, "proposition": "p", "relevance": "r", "quoted_passage": QUOTE, **over}


def test_read_marks_opened_and_pages(ex: ToolExecutor) -> None:
    s = state(turn=1)
    r = result(ex.execute(tool_use("r", "read_case", citation=CITE), s))
    body = json.loads(r["content"])
    assert not r["is_error"] and body["next_offset"] is None
    assert s.opened == {"[2021] KECA 100": 1}


def test_reopen_keeps_first_turn(ex: ToolExecutor) -> None:
    s = state(turn=1)
    ex.execute(tool_use("r", "read_case", citation=CITE), s)
    s.turn = 3
    ex.execute(tool_use("r2", "read_case", citation=CITE), s)
    assert s.opened["[2021] KECA 100"] == 1


def test_save_requires_read_first(ex: ToolExecutor) -> None:
    r = result(
        ex.execute(
            tool_use("1", "save_authority", **save_args(citation="[2019] KEHC 555 (KLR)")), state()
        )
    )
    assert r["is_error"] and "read_case" in r["content"]


def test_fabricated_quote_rejected_without_approval(ex: ToolExecutor) -> None:
    s = state()
    s.opened["[2021] KECA 100"] = 1
    r = result(
        ex.execute(
            tool_use(
                "2",
                "save_authority",
                **save_args(quoted_passage="this sentence was invented by the model"),
            ),
            s,
        )
    )
    assert r["is_error"] and "verbatim" in r["content"]


def test_short_quote_rejected(ex: ToolExecutor) -> None:
    s = state()
    s.opened["[2021] KECA 100"] = 1
    r = result(
        ex.execute(tool_use("2", "save_authority", **save_args(quoted_passage="A director")), s)
    )
    assert r["is_error"] and "too short" in r["content"]


def test_valid_save_needs_approval_with_expiry(ex: ToolExecutor) -> None:
    s = state()
    s.opened["[2021] KECA 100"] = 1
    out = ex.execute(tool_use("3", "save_authority", **save_args()), s)
    assert isinstance(out, NeedsApproval)
    assert out.request.tool_use_id == "3" and out.request.quoted_passage == QUOTE
    assert out.request.expires_at == FakeClock().now() + timedelta(hours=1)
    assert s.saved == []  # nothing recorded until the advocate approves


def test_unknown_tool_and_missing_case(ex: ToolExecutor) -> None:
    assert result(ex.execute(tool_use("7", "nope"), state()))["is_error"]
    assert result(ex.execute(tool_use("8", "read_case", citation="[1999] KEHC 1"), state()))[
        "is_error"
    ]


def test_malformed_input_is_reported_not_raised(ex: ToolExecutor) -> None:
    assert result(ex.execute(tool_use("9", "save_authority", citation=CITE), state()))["is_error"]
