"""Drives the engine for runs in `running`, in-process (MVP).

`advance_run` is the single idempotent entry point, so moving to a worker (arq/Celery)
later only means calling it from there. A lease prevents two workers advancing one run, and
the version check discards work if the run was cancelled or changed underneath it."""

import os
import socket
import uuid
from datetime import timedelta

import structlog
from kenya_case_research.logs import get_logger
from kenya_case_research.machine import RunConfig, advance
from kenya_case_research.ports import AuditEvent, Clock, ModelClient
from kenya_case_research.state import RunState, RunStatus
from sqlalchemy.orm import Session, sessionmaker

from app.db.runs import StaleRunState, SystemRunStore
from app.services.audit import AuditWriter, BufferedAuditSink
from app.services.events import RunEventWriter
from app.services.notes import build_note
from app.services.runstate import expires_at_for
from app.services.views import SourceFactory

log = get_logger(__name__)
LEASE = timedelta(minutes=10)


class RunAdvancer:
    def __init__(
        self,
        sessions: "sessionmaker[Session]",
        model: ModelClient,
        source_for: SourceFactory,
        clock: Clock,
        cfg: RunConfig,
    ) -> None:
        self._sessions, self._model, self._source_for = sessions, model, source_for
        self._clock, self._cfg = clock, cfg
        self._worker = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"

    def advance_run(self, run_id: uuid.UUID) -> None:
        now = self._clock.now()
        with self._sessions() as s:
            claimed = SystemRunStore(s).claim(run_id, self._worker, now, now + LEASE)
            s.commit()
        if claimed is None:
            log.info("advance_skipped", run_id=str(run_id), reason="not_claimable")
            return
        firm_id, version, raw = claimed
        with structlog.contextvars.bound_contextvars(run_id=str(run_id), firm_id=str(firm_id)):
            try:
                self._drive(run_id, firm_id, version, RunState.from_json(raw))
            finally:
                with self._sessions() as s:
                    SystemRunStore(s).release(run_id, self._worker)
                    s.commit()

    def recover(self) -> int:
        """Re-advance runs a crashed process left in `running` (lease expired)."""
        with self._sessions() as s:
            ids = SystemRunStore(s).stuck_ids(self._clock.now())
        for run_id in ids:
            self.advance_run(run_id)
        if ids:
            log.warning("runs_recovered", count=len(ids))
        return len(ids)

    def _drive(self, run_id: uuid.UUID, firm_id: uuid.UUID, version: int, state: RunState) -> None:
        sink = BufferedAuditSink()
        current = version

        def checkpoint(st: RunState) -> None:
            nonlocal current
            current = self._persist(run_id, firm_id, st, current, sink)

        try:
            advance(
                state,
                client=self._model,
                source=self._source_for(firm_id),
                audit=sink,
                clock=self._clock,
                cfg=self._cfg,
                checkpoint=checkpoint,
            )
        except StaleRunState:
            log.warning("advance_discarded", reason="run changed underneath (cancelled/expired)")
        except Exception as e:
            log.error("advance_crashed", error_type=type(e).__name__, exc_info=True)
            state.status = RunStatus.FAILED
            state.failure_reason = "internal_error"
            sink.emit(AuditEvent("run_failed", {"reason": "internal_error"}))
            try:
                self._persist(run_id, firm_id, state, current, sink)
            except StaleRunState:
                log.warning("advance_discarded", reason="run changed before failure was recorded")

    def _persist(
        self,
        run_id: uuid.UUID,
        firm_id: uuid.UUID,
        state: RunState,
        expected_version: int,
        sink: BufferedAuditSink,
    ) -> int:
        now = self._clock.now()
        with self._sessions() as s:
            version = SystemRunStore(s).save_state(
                run_id,
                firm_id,
                expected_version,
                state=state.to_json(),
                status=state.status.value,
                expires_at=expires_at_for(state),
                failure_reason=state.failure_reason,
                # Hold the lease only while running; release it when waiting on a human or done.
                lease_until=now + LEASE if state.status is RunStatus.RUNNING else None,
                now=now,
                note=(
                    build_note(state).model_dump(mode="json")
                    if state.status is RunStatus.COMPLETED
                    else None
                ),
            )
            sink.flush(AuditWriter(s, self._clock, firm_id), run_id)
            RunEventWriter(s, self._clock, firm_id, self._source_for).state_saved(
                run_id,
                previous_status=RunStatus.RUNNING,  # the advancer only drives running runs
                previous_decided=set(state.decisions),  # humans decide, never the advancer
                state=state,
            )
            s.commit()
        return version
