"""Map persisted runs to API shapes."""

from collections.abc import Callable
from uuid import UUID

from kenya_case_research.courts import authority_for
from kenya_case_research.sources import CaseSource
from kenya_case_research.state import RunState, RunStatus

from app.db.models import RunRecord
from app.schemas.runs import ApprovalOut, CaseRef, RedactionOut, ResearchNote, RunOut

SourceFactory = Callable[[UUID], CaseSource]


def run_view(run: RunRecord, source_for: SourceFactory) -> RunOut:
    return RunOut(
        id=run.id,
        status=RunStatus(run.status),
        matter_ref=run.matter_ref,
        redacted_question=run.redacted_question,
        redactions=[RedactionOut(**r) for r in run.redactions],
        pending_approvals=_pending(run, source_for),
        note=ResearchNote.model_validate(run.note) if run.note else None,
        failure_reason=run.failure_reason,
        created_at=run.created_at,
        updated_at=run.updated_at,
        expires_at=run.expires_at,
    )


def _pending(run: RunRecord, source_for: SourceFactory) -> list[ApprovalOut]:
    if run.status != RunStatus.AWAITING_AUTHORITY_APPROVAL.value or not run.state:
        return []
    state = RunState.from_json(run.state)
    source = source_for(run.firm_id)
    out = []
    for p in state.pending:
        if p.id in state.decisions:
            continue
        case = source.get(p.citation)
        court_name, weight = authority_for(p.case_key.split()[1])
        out.append(
            ApprovalOut(
                id=UUID(p.id),
                case=CaseRef(
                    citation=p.citation,
                    title=case.title if case else p.citation,
                    court=court_name,
                    weight=weight,
                ),
                proposition=p.proposition,
                quoted_passage=p.quoted_passage,
                relevance=p.relevance,
                expires_at=p.expires_at,
            )
        )
    return out
