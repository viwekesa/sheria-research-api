"""Helpers shared by everything that changes a run's persisted engine state."""

from datetime import datetime

from kenya_case_research import machine
from kenya_case_research.logs import get_logger
from kenya_case_research.ports import Clock
from kenya_case_research.state import RunState, RunStatus

from app.db.models import RunRecord
from app.services.audit import AuditWriter, BufferedAuditSink
from app.services.events import RunEventWriter, record_state_events

log = get_logger(__name__)


def expires_at_for(state: RunState) -> datetime | None:
    """The earliest undecided approval deadline while waiting for the advocate."""
    if state.status is not RunStatus.AWAITING_AUTHORITY_APPROVAL:
        return None
    open_ = [p.expires_at for p in state.pending if p.id not in state.decisions]
    return min(open_) if open_ else None


def save_run_state(
    run: RunRecord,
    state: RunState,
    sink: BufferedAuditSink,
    writer: AuditWriter,
    events: RunEventWriter,
    clock: Clock,
) -> None:
    """Write `state` onto a run row the caller holds locked. Releases any lease: a run is only
    ever in `running` while an advancer owns it, and an advancer re-claims explicitly."""
    record_state_events(events, run, state)  # diffs against the state still on the row
    run.state = state.to_json()
    run.status = state.status.value
    run.expires_at = expires_at_for(state)
    run.failure_reason = state.failure_reason
    run.version += 1
    run.updated_at = clock.now()
    run.locked_by = None
    run.lease_until = None
    sink.flush(writer, run.id)


def expire_overdue_approvals(
    run: RunRecord, writer: AuditWriter, events: RunEventWriter, clock: Clock
) -> bool:
    """Pending authority approvals past their deadline are denied (expire to deny). The run
    continues. The caller holds the row lock and commits. Returns True if anything expired."""
    if run.status != RunStatus.AWAITING_AUTHORITY_APPROVAL.value or run.state is None:
        return False
    state = RunState.from_json(run.state)
    sink = BufferedAuditSink()
    before = len(state.decisions)
    machine.expire_overdue(state, audit=sink, clock=clock)
    if len(state.decisions) == before:
        return False
    save_run_state(run, state, sink, writer, events, clock)
    log.warning("approvals_expired", run_id=str(run.id), count=len(state.decisions) - before)
    return True
