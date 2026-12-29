from kenya_case_research.audit_report import CitationStatus, citation_audit, render_text
from kenya_case_research.machine import start
from kenya_case_research.state import SavedAuthority


def test_citation_audit_statuses() -> None:
    state = start("q")
    state.opened = {"[2021] KECA 100": 1, "[2019] KEHC 555": 1}
    state.saved = [SavedAuthority("[2021] KECA 100", "[2021] KECA 100 (KLR)", "p", "q", "")]
    final = "[2021] KECA 100 (KLR), [2019] KEHC 555 (KLR), [2020] KEHC 9 (KLR)"
    rows = citation_audit(state, final)
    assert {r.citation: r.status for r in rows} == {
        "[2020] KEHC 9": CitationStatus.UNVERIFIED,
        "[2019] KEHC 555": CitationStatus.PARTIAL,
        "[2021] KECA 100": CitationStatus.VERIFIED,
    }
    report = render_text(rows)
    assert "[2021] KECA 100: VERIFIED" in report and "NOT checked" in report


def test_no_citations() -> None:
    assert "No neutral citations" in render_text(citation_audit(start("q"), "nothing here"))
