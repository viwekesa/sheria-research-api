"""Run events for the SSE stream: written with the state change they describe, replayed by
`id` (`Last-Event-ID`).

Event payloads hold ids, statuses, citations and verified quotes. They never hold the
question text, and search queries are not echoed in progress messages."""

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from fastapi.concurrency import run_in_threadpool
from kenya_case_research.citations import cite_key
from kenya_case_research.logs import get_logger
from kenya_case_research.ports import Clock
from kenya_case_research.state import TERMINAL, RunState, RunStatus
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import RunEventRow, RunRecord
from app.db.runs import RunRepo
from app.services.views import SourceFactory, approval_out

log = get_logger(__name__)
STATUS = "run.status"
PROGRESS = "run.progress"
REQUESTED = "approval.requested"
RESOLVED = "approval.resolved"
COMPLETED = "run.completed"
FAILED = "run.failed"
FINAL_STATUSES = frozenset(s.value for s in TERMINAL)
# `completed` and `failed` end with their own event (`run.completed` / `run.failed`), which is
# written after the status event, so only these two statuses end a stream on their own.
_STATUS_ONLY_FINAL = frozenset({RunStatus.CANCELLED.value, RunStatus.EXPIRED.value})


class RunEventWriter:
    """Adds events to the caller's session; the caller commits with the state change."""

    def __init__(
        self, session: Session, clock: Clock, firm_id: uuid.UUID, source_for: SourceFactory
    ) -> None:
        self._s, self._clock, self._firm, self._source_for = session, clock, firm_id, source_for

    def emit(self, run_id: uuid.UUID, event: str, payload: dict[str, Any]) -> None:
        self._s.add(
            RunEventRow(
                firm_id=self._firm,
                run_id=run_id,
                event=event,
                payload=payload,
                created_at=self._clock.now(),
            )
        )

    def status(self, run_id: uuid.UUID, status: RunStatus) -> None:
        self.emit(run_id, STATUS, {"status": status.value})

    def state_saved(
        self,
        run_id: uuid.UUID,
        *,
        previous_status: RunStatus,
        previous_decided: set[str],
        state: RunState,
    ) -> None:
        """Describe what changed between the previously saved state and `state`."""
        for approval_id, d in state.decisions.items():
            if approval_id not in previous_decided:
                self.emit(
                    run_id, RESOLVED, {"approval_id": approval_id, "decision": d.decision.value}
                )
        if state.status is RunStatus.RUNNING and _just_asked_for_tools(state):
            for message in _progress_messages(state):
                self.emit(run_id, PROGRESS, {"message": message})
        if state.status is previous_status:
            return
        self.status(run_id, state.status)
        if state.status is RunStatus.AWAITING_AUTHORITY_APPROVAL:
            source = self._source_for(self._firm)
            for p in state.pending:
                if p.id not in state.decisions:
                    card = approval_out(p, source)
                    self.emit(run_id, REQUESTED, card.model_dump(mode="json"))
        elif state.status is RunStatus.COMPLETED:
            self.emit(run_id, COMPLETED, {"run_id": str(run_id)})
        elif state.status is RunStatus.FAILED:
            self.emit(run_id, FAILED, {"reason": state.failure_reason or "unknown"})


def _just_asked_for_tools(state: RunState) -> bool:
    return bool(state.messages) and state.messages[-1]["role"] == "assistant"


def _progress_messages(state: RunState) -> list[str]:
    out: list[str] = []
    for block in state.messages[-1]["content"]:
        if block.get("type") != "tool_use":
            continue
        if block["name"] == "read_case":
            key = cite_key(str(block["input"].get("citation", "")))
            out.append(f"Reading {key} (KLR)" if key else "Reading a judgment")
        elif block["name"] == "search_cases":
            out.append("Searching the corpus")
    return out


def record_state_events(writer: RunEventWriter, run: RunRecord, new_state: RunState) -> None:
    """For callers that hold the run row: diff against the state currently stored on it.
    Call before overwriting `run.state`."""
    previous = RunState.from_json(run.state) if run.state else None
    writer.state_saved(
        run.id,
        previous_status=RunStatus(run.status),
        previous_decided=set(previous.decisions) if previous else set(),
        state=new_state,
    )


@dataclass(frozen=True)
class StoredEvent:
    id: int
    event: str
    payload: dict[str, Any]


class RunEventReader:
    """Short-lived sessions only: a stream must not hold a database connection open."""

    def __init__(self, sessions: "sessionmaker[Session]") -> None:
        self._sessions = sessions

    def after(
        self, firm_id: uuid.UUID, run_id: uuid.UUID, last_id: int, limit: int
    ) -> list[StoredEvent]:
        q = (
            select(RunEventRow)
            .where(
                RunEventRow.firm_id == firm_id,
                RunEventRow.run_id == run_id,
                RunEventRow.id > last_id,
            )
            .order_by(RunEventRow.id)
            .limit(limit)
        )
        with self._sessions() as s:
            return [StoredEvent(r.id, r.event, r.payload) for r in s.execute(q).scalars()]

    def owns(self, firm_id: uuid.UUID, user_id: uuid.UUID, run_id: uuid.UUID) -> bool:
        """Runs are private to the advocate who created them (same rule as `GET /runs/{id}`)."""
        with self._sessions() as s:
            return RunRepo(s, firm_id, user_id).get(run_id) is not None

    def is_final(self, firm_id: uuid.UUID, run_id: uuid.UUID) -> bool:
        q = select(RunRecord.status).where(RunRecord.id == run_id, RunRecord.firm_id == firm_id)
        with self._sessions() as s:
            status = s.execute(q).scalar_one_or_none()
        return status is None or status in FINAL_STATUSES


def is_final_event(e: StoredEvent) -> bool:
    """The last event ever written for a run."""
    return e.event in (COMPLETED, FAILED) or (
        e.event == STATUS and e.payload.get("status") in _STATUS_ONLY_FINAL
    )


def format_sse(e: StoredEvent) -> str:
    return f"id: {e.id}\nevent: {e.event}\ndata: {json.dumps(e.payload, separators=(',', ':'))}\n\n"


@dataclass(frozen=True)
class StreamConfig:
    poll_seconds: float
    max_seconds: int
    heartbeat_seconds: float = 15.0
    batch: int = 100


async def stream_events(
    reader: RunEventReader,
    firm_id: uuid.UUID,
    run_id: uuid.UUID,
    last_id: int,
    cfg: StreamConfig,
    disconnected: Callable[[], Awaitable[bool]],
) -> AsyncIterator[str]:
    """Replay events after `last_id`, then follow new ones until the run's last event, the
    client leaving, or `max_seconds` (the client reconnects with `Last-Event-ID`)."""
    log.info("sse_opened", run_id=str(run_id), after_id=last_id)
    yield "retry: 3000\n\n"
    deadline = time.monotonic() + cfg.max_seconds
    quiet_since = time.monotonic()
    reason = "max_duration"
    while time.monotonic() < deadline:
        if await disconnected():
            reason = "client_disconnected"
            break
        batch = await run_in_threadpool(reader.after, firm_id, run_id, last_id, cfg.batch)
        if not batch and await run_in_threadpool(reader.is_final, firm_id, run_id):
            # Read the final status first, then the events: anything committed with it is seen.
            batch = await run_in_threadpool(reader.after, firm_id, run_id, last_id, cfg.batch)
            if not batch:
                reason = "run_finished"
                break
        if batch:
            for event in batch:
                yield format_sse(event)
            last_id = batch[-1].id
            quiet_since = time.monotonic()
            if any(is_final_event(e) for e in batch):
                reason = "run_finished"
                break
            continue
        if time.monotonic() - quiet_since >= cfg.heartbeat_seconds:
            yield ": keepalive\n\n"
            quiet_since = time.monotonic()
        await asyncio.sleep(cfg.poll_seconds)
    log.info("sse_closed", run_id=str(run_id), reason=reason, last_id=last_id)


__all__ = [
    "RunEventWriter",
    "RunEventReader",
    "StoredEvent",
    "StreamConfig",
    "format_sse",
    "is_final_event",
    "stream_events",
]
