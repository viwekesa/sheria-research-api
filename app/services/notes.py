"""Checkpoint 3: the final research note with its citation audit."""

from kenya_case_research.audit_report import citation_audit
from kenya_case_research.state import RunState

from app.schemas.runs import AuthorityOut, CitationAuditRow, ResearchNote

DISCLAIMER = (
    "Research aid, not legal advice. Every authority must be verified against the official "
    "report. This tool does not check subsequent history (appeals, overruling, statutory "
    "amendment); the advocate must. VERIFIED means the quoted passage exists in the judgment "
    "and the advocate approved it, not that the decision is still good law."
)


def build_note(state: RunState) -> ResearchNote:
    final = state.final_text or ""
    return ResearchNote(
        markdown=final,
        authorities=[
            AuthorityOut(citation=s.citation, proposition=s.proposition, quote=s.quote, note=s.note)
            for s in state.saved
        ],
        citation_audit=[
            CitationAuditRow(citation=r.citation, status=r.status.value)
            for r in citation_audit(state, final)
        ],
        disclaimer=DISCLAIMER,
    )
