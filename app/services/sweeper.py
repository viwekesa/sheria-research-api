"""Periodic housekeeping: expire overdue approvals to deny and resume stranded runs.

Everything here is idempotent and safe to run on several workers: each run is handled under
its row lock after re-checking the condition."""

import uuid
from dataclasses import dataclass

from kenya_case_research.logs import get_logger
from kenya_case_research.ports import Clock
from kenya_case_research.state import RunStatus
from sqlalchemy.orm import Session, sessionmaker

from app.db.runs import SystemRunStore
from app.services.advancer import RunAdvancer
from app.services.audit import AuditWriter
from app.services.events import RunEventWriter
from app.services.runstate import expire_overdue_approvals
from app.services.views import SourceFactory

log = get_logger(__name__)


@dataclass(frozen=True)
class SweepResult:
    outbound_expired: int
    approvals_expired: int
    runs_advanced: int


class Sweeper:
    def __init__(
        self,
        sessions: "sessionmaker[Session]",
        clock: Clock,
        advancer: RunAdvancer | None,
        source_for: SourceFactory,
    ) -> None:
        self._sessions, self._clock, self._advancer = sessions, clock, advancer
        self._source_for = source_for

    def run_once(self) -> SweepResult:
        now = self._clock.now()
        with self._sessions() as s:
            store = SystemRunStore(s)
            outbound = store.overdue_ids(RunStatus.AWAITING_OUTBOUND_APPROVAL.value, now)
            authority = store.overdue_ids(RunStatus.AWAITING_AUTHORITY_APPROVAL.value, now)
        n_outbound = sum(self._expire_outbound(i) for i in outbound)
        n_auth = sum(self._expire_approvals(i) for i in authority)
        advanced = self._advancer.recover() if self._advancer else 0
        result = SweepResult(n_outbound, n_auth, advanced)
        if any((n_outbound, n_auth, advanced)):
            log.info(
                "sweep_done",
                outbound_expired=n_outbound,
                approvals_expired=n_auth,
                advanced=advanced,
            )
        return result

    def _expire_outbound(self, run_id: uuid.UUID) -> int:
        with self._sessions() as s:
            run = SystemRunStore(s).lock(run_id)
            now = self._clock.now()
            if (
                run is None
                or run.status != RunStatus.AWAITING_OUTBOUND_APPROVAL.value
                or run.expires_at is None
                or run.expires_at > now
            ):
                return 0  # someone else got there first
            run.status = RunStatus.EXPIRED.value
            run.version += 1
            run.updated_at = now
            AuditWriter(s, self._clock, run.firm_id).record(
                "run_expired", {"step": "outbound"}, run_id=run.id
            )
            RunEventWriter(s, self._clock, run.firm_id, self._source_for).status(
                run.id, RunStatus.EXPIRED
            )
            s.commit()
            log.warning("run_expired", run_id=str(run.id), step="outbound")
            return 1

    def _expire_approvals(self, run_id: uuid.UUID) -> int:
        with self._sessions() as s:
            run = SystemRunStore(s).lock(run_id)
            if run is None:
                return 0
            expired = expire_overdue_approvals(
                run,
                AuditWriter(s, self._clock, run.firm_id),
                RunEventWriter(s, self._clock, run.firm_id, self._source_for),
                self._clock,
            )
            s.commit()
            return int(expired)
