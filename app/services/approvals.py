"""Checkpoint 2: the advocate approves or denies each authority.

By the time an approval exists the engine has already verified the quoted passage verbatim
against the judgment, so human time is only spent on real candidates. Pending approvals that
pass `expires_at` are denied. The run resumes only once every approval of the turn is decided,
and all tool results then go back to the model together."""

import uuid
from dataclasses import dataclass

from kenya_case_research import machine
from kenya_case_research.logs import get_logger
from kenya_case_research.ports import Clock
from kenya_case_research.state import (
    ApprovalDecision,
    Decision,
    InvalidTransition,
    RunState,
    RunStatus,
)
from sqlalchemy.orm import Session

from app.core.auth import Principal
from app.core.errors import ProblemError
from app.db.models import RunRecord
from app.db.runs import RunRepo
from app.schemas.approvals import BatchItemIn
from app.schemas.runs import RunOut
from app.services import idempotency
from app.services.audit import AuditWriter, BufferedAuditSink
from app.services.events import RunEventWriter
from app.services.runstate import expire_overdue_approvals, save_run_state
from app.services.views import SourceFactory, run_view

log = get_logger(__name__)


@dataclass(frozen=True)
class DecisionResult:
    run: RunOut
    replayed: bool
    advance: bool  # True when this request completed the turn and the run is `running` again


def _err(type: str, title: str, status: int, detail: str | None = None) -> ProblemError:
    return ProblemError(type, title, status, detail)


class ApprovalService:
    def __init__(
        self, session: Session, principal: Principal, *, clock: Clock, source_for: SourceFactory
    ) -> None:
        self._s, self._p, self._clock, self._source_for = session, principal, clock, source_for
        self._repo = RunRepo(session, principal.firm_id, principal.user_id)
        self._audit = AuditWriter(session, clock, principal.firm_id)
        self._events = RunEventWriter(session, clock, principal.firm_id, source_for)

    def decide(
        self,
        run_id: uuid.UUID,
        items: list[BatchItemIn],
        *,
        route: str,
        idempotency_key: str | None,
    ) -> DecisionResult:
        run = self._repo.get(run_id, lock=True)  # serialises double-clicks and the advancer
        if run is None:
            raise _err("run.not_found", "Run not found", 404)

        req_hash = idempotency.request_hash(
            {"d": [[str(i.approval_id), i.decision, i.note or ""] for i in items]}
        )
        if idempotency_key:
            stored = idempotency.lookup(self._s, self._p.firm_id, route, idempotency_key, req_hash)
            if stored:
                log.info("idempotent_replay", run_id=str(run_id), route="authorities")
                return DecisionResult(RunOut.model_validate(stored.body), True, False)

        # Expiry first: an overdue approval is already denied, whatever the advocate clicks.
        if expire_overdue_approvals(run, self._audit, self._events, self._clock):
            self._s.commit()
        if run.status != RunStatus.AWAITING_AUTHORITY_APPROVAL.value or run.state is None:
            self._raise_for_unmatched(run, items)
        assert run.state is not None
        state = RunState.from_json(run.state)
        self._validate(state, items)

        sink = BufferedAuditSink()
        decisions = [
            ApprovalDecision(
                str(i.approval_id),
                Decision.APPROVE if i.decision == "approve" else Decision.DENY,
                i.note or "",
                decided_by=str(self._p.user_id),
            )
            for i in items
        ]
        try:
            machine.resolve_approvals(state, decisions, audit=sink, clock=self._clock)
        except InvalidTransition as e:  # pre-validated above; this is the safety net
            raise _err("run.invalid_state", "Run is not awaiting these approvals", 409) from e
        save_run_state(run, state, sink, self._audit, self._events, self._clock)

        out = run_view(run, self._source_for)
        if idempotency_key:
            idempotency.store(
                self._s,
                self._clock,
                self._p.firm_id,
                route,
                idempotency_key,
                req_hash,
                200,
                out.model_dump(mode="json"),
            )
        self._s.commit()
        log.info(
            "authorities_decided",
            run_id=str(run.id),
            decided=len(items),
            status=state.status.value,
        )
        return DecisionResult(out, False, state.status is RunStatus.RUNNING)

    # --- validation ---------------------------------------------------------------------

    def _validate(self, state: RunState, items: list[BatchItemIn]) -> None:
        pending = {p.id for p in state.pending}
        for item in items:
            aid = str(item.approval_id)
            if aid not in pending:
                raise _err("approval.not_found", "Approval not found", 404)
            prior = state.decisions.get(aid)
            if prior is not None and prior.decision is Decision.EXPIRED:
                raise _err(
                    "approval.expired",
                    "The approval expired and was treated as denied",
                    409,
                    "The advocate did not decide before the deadline.",
                )
            if prior is not None:
                raise _err("approval.already_decided", "Approval already decided", 409)

    def _raise_for_unmatched(self, record: RunRecord, items: list[BatchItemIn]) -> None:
        """The run is not waiting for approvals (any more). Say why, precisely."""
        if record.state is not None:
            state = RunState.from_json(record.state)
            for item in items:
                prior = state.decisions.get(str(item.approval_id))
                if prior is not None and prior.decision is Decision.EXPIRED:
                    raise _err(
                        "approval.expired",
                        "The approval expired and was treated as denied",
                        409,
                        "The advocate did not decide before the deadline.",
                    )
        raise _err(
            "run.invalid_state",
            "Run is not awaiting authority approvals",
            409,
            f"The run is {record.status}.",
        )
