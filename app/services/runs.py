"""Run lifecycle for Checkpoint 1 (outbound check) and cancellation.

Rules enforced here: the raw question is redacted in memory and never stored, logged or
audited; every query is scoped to the principal's firm and user; every state change writes
an audit event; approvals past `expires_at` fail closed (the run expires)."""

import base64
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

import structlog
from kenya_case_research import machine
from kenya_case_research.checkpoints import Redaction, redact
from kenya_case_research.logs import get_logger
from kenya_case_research.ports import Clock
from kenya_case_research.state import TERMINAL, InvalidTransition, RunState, RunStatus
from sqlalchemy.orm import Session

from app.core.auth import Principal
from app.core.errors import ProblemError
from app.db.models import RunRecord
from app.db.runs import RunRepo
from app.schemas.runs import CreateRunIn, OutboundIn, ResearchNote, RunOut, RunPage
from app.services import idempotency
from app.services.audit import AuditWriter, BufferedAuditSink
from app.services.events import RunEventWriter, record_state_events
from app.services.runstate import expire_overdue_approvals
from app.services.views import SourceFactory, run_view

log = get_logger(__name__)


@dataclass(frozen=True)
class ServiceConfig:
    outbound_ttl: timedelta
    model_available: bool


@dataclass(frozen=True)
class OutboundResult:
    run: RunOut
    replayed: bool
    advance: bool  # True only when this request moved the run to `running`


def _not_found() -> ProblemError:
    return ProblemError("run.not_found", "Run not found", 404)


def _invalid_state(run: RunRecord) -> ProblemError:
    return ProblemError(
        "run.invalid_state",
        "Run is not in a state that allows this action",
        409,
        f"The run is {run.status}.",
    )


def _counts(found: list[Redaction]) -> dict[str, int]:
    return {r.label: r.count for r in found}


def encode_cursor(created_at: datetime, run_id: uuid.UUID) -> str:
    return base64.urlsafe_b64encode(f"{created_at.isoformat()}|{run_id}".encode()).decode()


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        raw = base64.urlsafe_b64decode(cursor.encode()).decode()
        ts, rid = raw.split("|")
        return datetime.fromisoformat(ts), uuid.UUID(rid)
    except ValueError as e:
        raise ProblemError("request.invalid_cursor", "Invalid cursor", 422) from e


class RunService:
    def __init__(
        self,
        session: Session,
        principal: Principal,
        *,
        clock: Clock,
        source_for: SourceFactory,
        cfg: ServiceConfig,
    ) -> None:
        self._s, self._p, self._clock, self._source_for, self._cfg = (
            session,
            principal,
            clock,
            source_for,
            cfg,
        )
        self._repo = RunRepo(session, principal.firm_id, principal.user_id)
        self._audit = AuditWriter(session, clock, principal.firm_id)
        self._events = RunEventWriter(session, clock, principal.firm_id, source_for)

    # --- Checkpoint 1 -------------------------------------------------------------------

    def create(self, body: CreateRunIn) -> RunOut:
        redacted, found = redact(body.question)  # the raw text goes no further than here
        now = self._clock.now()
        run = RunRecord(
            id=uuid.uuid4(),
            firm_id=self._p.firm_id,
            created_by=self._p.user_id,
            status=RunStatus.AWAITING_OUTBOUND_APPROVAL.value,
            matter_ref=body.matter_ref,
            redacted_question=redacted,
            redactions=[{"label": r.label, "count": r.count} for r in found],
            state=None,
            version=0,
            expires_at=now + self._cfg.outbound_ttl,
            created_at=now,
            updated_at=now,
        )
        self._repo.add(run)
        self._s.flush()  # the run row must exist before its events reference it
        self._events.status(run.id, RunStatus.AWAITING_OUTBOUND_APPROVAL)
        self._audit.record(
            "run_created",
            {"question_chars": len(redacted), "redactions": _counts(found)},
            run_id=run.id,
            actor_id=self._p.user_id,
        )
        self._s.commit()
        log.info("run_created", run_id=str(run.id), redactions=_counts(found))
        return run_view(run, self._source_for)

    def outbound(
        self, run_id: uuid.UUID, body: OutboundIn, idempotency_key: str | None
    ) -> OutboundResult:
        run = self._repo.get(run_id, lock=True)  # row lock serialises concurrent requests
        if run is None:
            raise _not_found()
        revised, found = (
            redact(body.revised_question) if body.revised_question is not None else (None, [])
        )
        route = f"POST /runs/{run_id}/outbound"
        req_hash = idempotency.request_hash({"decision": body.decision, "revised": revised})
        if idempotency_key:
            stored = idempotency.lookup(self._s, self._p.firm_id, route, idempotency_key, req_hash)
            if stored:
                log.info("idempotent_replay", run_id=str(run_id), route="outbound")
                return OutboundResult(RunOut.model_validate(stored.body), True, False)

        self._reject_if_expired(run)
        if run.status != RunStatus.AWAITING_OUTBOUND_APPROVAL.value:
            raise _invalid_state(run)

        advance = False
        if body.decision == "send":
            if not self._cfg.model_available:
                raise ProblemError("model.not_configured", "The AI service is not configured", 503)
            run.state = machine.start(run.redacted_question).to_json()
            self._transition(run, RunStatus.RUNNING, expires_at=None)
            self._audit.record(
                "outbound_approved",
                {"chars": len(run.redacted_question), "redactions": run.redactions},
                run_id=run.id,
                actor_id=self._p.user_id,
            )
            advance = True
        elif body.decision == "edit":
            assert revised is not None
            run.redacted_question = revised
            run.redactions = [{"label": r.label, "count": r.count} for r in found]
            self._touch(run)
            self._audit.record(
                "outbound_edited",
                {"chars": len(revised), "redactions": _counts(found)},
                run_id=run.id,
                actor_id=self._p.user_id,
            )
        else:
            self._transition(run, RunStatus.CANCELLED, expires_at=None)
            self._audit.record("outbound_cancelled", run_id=run.id, actor_id=self._p.user_id)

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
        log.info("outbound_decided", run_id=str(run.id), decision=body.decision)
        return OutboundResult(out, False, advance)

    # --- Reads ---------------------------------------------------------------------------

    def get(self, run_id: uuid.UUID) -> RunOut:
        run = self._repo.get(run_id)
        if run is None:
            raise _not_found()
        # Lazy expiry so a reader never sees a stale pending step; the sweeper covers the rest.
        if self._overdue(run) or self._approvals_overdue(run):
            locked = self._repo.get(run_id, lock=True)
            if locked is not None:
                if self._overdue(locked):
                    self._expire(locked)
                else:
                    expire_overdue_approvals(locked, self._audit, self._events, self._clock)
                self._s.commit()
                run = locked
        return run_view(run, self._source_for)

    def note(self, run_id: uuid.UUID) -> ResearchNote:
        """The final note with its citation audit (Checkpoint 3 data)."""
        run = self._repo.get(run_id)
        if run is None:
            raise _not_found()
        if run.status != RunStatus.COMPLETED.value or not run.note:
            raise ProblemError(
                "run.not_completed", "The run has no note yet", 409, f"The run is {run.status}."
            )
        return ResearchNote.model_validate(run.note)

    def list(
        self,
        *,
        status: RunStatus | None,
        matter_ref: str | None,
        created_from: datetime | None,
        created_to: datetime | None,
        limit: int,
        cursor: str | None,
    ) -> RunPage:
        rows = self._repo.list(
            status=status.value if status else None,
            matter_ref=matter_ref,
            created_from=created_from,
            created_to=created_to,
            limit=limit + 1,
            after=decode_cursor(cursor) if cursor else None,
        )
        page = rows[:limit]
        nxt = encode_cursor(page[-1].created_at, page[-1].id) if len(rows) > limit else None
        return RunPage(items=[run_view(r, self._source_for) for r in page], next_cursor=nxt)

    # --- Cancel --------------------------------------------------------------------------

    def cancel(self, run_id: uuid.UUID, idempotency_key: str | None) -> tuple[RunOut, bool]:
        run = self._repo.get(run_id, lock=True)
        if run is None:
            raise _not_found()
        route = f"POST /runs/{run_id}/cancel"
        req_hash = idempotency.request_hash({"decision": "cancel"})
        if idempotency_key:
            stored = idempotency.lookup(self._s, self._p.firm_id, route, idempotency_key, req_hash)
            if stored:
                return RunOut.model_validate(stored.body), True
        self._reject_if_expired(run)
        if RunStatus(run.status) in TERMINAL:
            raise _invalid_state(run)

        if run.state is not None:
            sink = BufferedAuditSink()
            state = RunState.from_json(run.state)
            try:
                machine.cancel(state, audit=sink, clock=self._clock)
            except InvalidTransition as e:
                raise _invalid_state(run) from e
            record_state_events(self._events, run, state)  # resolved approvals + cancelled
            run.state = state.to_json()
            sink.flush(self._audit, run.id)
        self._transition(run, RunStatus.CANCELLED, expires_at=None, emit=run.state is None)
        self._audit.record("run_cancelled", run_id=run.id, actor_id=self._p.user_id)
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
        log.info("run_cancelled", run_id=str(run.id))
        return out, False

    # --- helpers -------------------------------------------------------------------------

    def _approvals_overdue(self, run: RunRecord) -> bool:
        return (
            run.status == RunStatus.AWAITING_AUTHORITY_APPROVAL.value
            and run.expires_at is not None
            and run.expires_at <= self._clock.now()
        )

    def _overdue(self, run: RunRecord) -> bool:
        return (
            run.status == RunStatus.AWAITING_OUTBOUND_APPROVAL.value
            and run.expires_at is not None
            and run.expires_at <= self._clock.now()
        )

    def _reject_if_expired(self, run: RunRecord) -> None:
        """Pending approvals expire to deny. Persist the expiry, then refuse the action."""
        if self._overdue(run):
            self._expire(run)
            self._s.commit()
            raise ProblemError(
                "run.expired",
                "The outbound approval expired",
                409,
                "Start a new run; unapproved questions are never sent.",
            )

    def _expire(self, run: RunRecord) -> None:
        self._transition(run, RunStatus.EXPIRED, expires_at=run.expires_at)
        self._audit.record("run_expired", {"step": "outbound"}, run_id=run.id)
        log.warning("run_expired", run_id=str(run.id), step="outbound")

    def _transition(
        self, run: RunRecord, status: RunStatus, *, expires_at: datetime | None, emit: bool = True
    ) -> None:
        run.status = status.value
        run.expires_at = expires_at
        self._touch(run)
        if emit:
            self._events.status(run.id, status)

    def _touch(self, run: RunRecord) -> None:
        run.version += 1
        run.updated_at = self._clock.now()
        structlog.contextvars.bind_contextvars(run_id=str(run.id))
