"""Checkpoint 3: classify every neutral citation in the final answer."""

from dataclasses import dataclass
from enum import StrEnum

from .citations import CITATION_RE
from .state import RunState


class CitationStatus(StrEnum):
    VERIFIED = "VERIFIED"  # opened and approved by the advocate
    PARTIAL = "PARTIAL"  # opened but not approved
    UNVERIFIED = "UNVERIFIED"  # never opened: possible hallucination


@dataclass(frozen=True)
class CitationAuditRow:
    citation: str  # canonical key, e.g. "[2021] KECA 100"
    status: CitationStatus


_TEXT = {
    CitationStatus.VERIFIED: "VERIFIED   opened this session and approved by advocate",
    CitationStatus.PARTIAL: "PARTIAL    opened but NOT approved - check before relying",
    CitationStatus.UNVERIFIED: "UNVERIFIED not opened this session - possible hallucination",
}


def citation_audit(state: RunState, final_text: str) -> list[CitationAuditRow]:
    approved = {s.key for s in state.saved}
    cited = {f"[{y}] {c} {n}" for y, c, n in CITATION_RE.findall(final_text)}
    rows = []
    for key in sorted(cited):
        if key in approved:
            status = CitationStatus.VERIFIED
        elif key in state.opened:
            status = CitationStatus.PARTIAL
        else:
            status = CitationStatus.UNVERIFIED
        rows.append(CitationAuditRow(key, status))
    return rows


def render_text(rows: list[CitationAuditRow]) -> str:
    lines = ["", "=== CITATION AUDIT ==="]
    if not rows:
        lines.append("No neutral citations found in the answer.")
    lines += [f"  {r.citation}: {_TEXT[r.status]}" for r in rows]
    lines.append("Subsequent history (appeals/overruling) is NOT checked by this tool.")
    return "\n".join(lines)
