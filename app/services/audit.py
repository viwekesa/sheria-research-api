"""Audit trail writer. Events carry actor, firm, run, type and time. Never put raw question
text or judgment bodies in `detail`."""

import uuid
from datetime import datetime
from typing import Any

from kenya_case_research.ports import AuditEvent, Clock
from sqlalchemy.orm import Session

from app.db.models import AuditEventRow


class AuditWriter:
    def __init__(self, session: Session, clock: Clock, firm_id: uuid.UUID) -> None:
        self._s, self._clock, self._firm = session, clock, firm_id

    def record(
        self,
        event: str,
        detail: dict[str, Any] | None = None,
        *,
        run_id: uuid.UUID | None = None,
        actor_id: uuid.UUID | None = None,
        at: datetime | None = None,
    ) -> None:
        self._s.add(
            AuditEventRow(
                ts=at or self._clock.now(),
                firm_id=self._firm,
                run_id=run_id,
                actor_id=actor_id,
                actor_type="user" if actor_id else "system",
                event=event,
                detail=detail or {},
            )
        )


class BufferedAuditSink:
    """Collects engine events; the caller flushes them in the same transaction that saves
    the run state, so the audit trail and the state never disagree."""

    def __init__(self) -> None:
        self._events: list[AuditEvent] = []

    def emit(self, event: AuditEvent) -> None:
        self._events.append(event)

    def drain(self) -> list[AuditEvent]:
        events, self._events = self._events, []
        return events

    def flush(self, writer: AuditWriter, run_id: uuid.UUID) -> None:
        for e in self.drain():
            actor = _as_uuid(e.actor)
            writer.record(e.event, e.detail, run_id=run_id, actor_id=actor)


def _as_uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None
