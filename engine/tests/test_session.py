import json

from kenya_case_research.session import ResearchSession
from conftest import scripted_input, tool_use

QUOTE = "A director is not personally liable for the debts of the company"


def open_a(s):
    return s.handle(tool_use("r", "read_case", citation="[2021] KECA 100 (KLR)"))


def test_read_marks_opened_and_pages(corpus):
    s = ResearchSession(corpus)
    r = open_a(s)
    body = json.loads(r["content"])
    assert not r["is_error"] and body["next_offset"] is None
    assert "[2021] KECA 100" in s.opened


def test_save_requires_read_first(corpus):
    s = ResearchSession(corpus, scripted_input())
    r = s.handle(tool_use("1", "save_authority", citation="[2019] KEHC 555 (KLR)",
                          proposition="p", quoted_passage=QUOTE, relevance="r"))
    assert r["is_error"] and "read_case" in r["content"]


def test_fabricated_quote_rejected_without_asking_human(corpus):
    s = ResearchSession(corpus, scripted_input())  # any input() call would raise
    open_a(s)
    r = s.handle(tool_use("2", "save_authority", citation="[2021] KECA 100 (KLR)",
                          proposition="p", relevance="r",
                          quoted_passage="this sentence was invented by the model"))
    assert r["is_error"] and "verbatim" in r["content"]
    assert s.saved == []


def test_approve_and_deny(corpus):
    s = ResearchSession(corpus, scripted_input("a", "good", "d", "wrong point"))
    open_a(s)
    args = dict(citation="[2021] KECA 100 (KLR)", proposition="p", relevance="r",
                quoted_passage=QUOTE)
    ok = s.handle(tool_use("3", "save_authority", **args))
    assert not ok["is_error"] and len(s.saved) == 1
    no = s.handle(tool_use("4", "save_authority", **args))
    assert no["is_error"] and "Do not rely" in no["content"] and len(s.saved) == 1


def test_citation_audit_statuses(corpus):
    s = ResearchSession(corpus, scripted_input("a", ""))
    open_a(s)
    s.handle(tool_use("5", "read_case", citation="[2019] KEHC 555 (KLR)"))
    s.handle(tool_use("6", "save_authority", citation="[2021] KECA 100 (KLR)",
                      proposition="p", relevance="r", quoted_passage=QUOTE))
    report = s.citation_audit("[2021] KECA 100 (KLR), [2019] KEHC 555 (KLR), [2020] KEHC 9 (KLR)")
    assert "[2021] KECA 100: VERIFIED" in report
    assert "[2019] KEHC 555: PARTIAL" in report
    assert "[2020] KEHC 9: UNVERIFIED" in report


def test_unknown_tool_and_missing_case(corpus):
    s = ResearchSession(corpus)
    assert s.handle(tool_use("7", "nope"))["is_error"]
    assert s.handle(tool_use("8", "read_case", citation="[1999] KEHC 1"))["is_error"]
