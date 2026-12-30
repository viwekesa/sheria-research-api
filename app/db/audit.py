"""Read access to the audit trail, scoped to one firm. Writes go through `AuditWriter`; the
table is append-only (a trigger rejects UPDATE, DELETE and TRUNCATE)."""

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import AuditEventRow


class AuditRepo:
    def __init__(self, session: Session, firm_id: uuid.UUID) -> None:
        self._s, self._firm = session, firm_id

    def search(
        self,
        *,
        run_id: uuid.UUID | None,
        actor_id: uuid.UUID | None,
        system_only: bool,
        event: str | None,
        ts_from: datetime | None,
        ts_to: datetime | None,
        limit: int,
        before_id: int | None,
    ) -> list[AuditEventRow]:
        """Newest first. Keyset-paginated on the row id."""
        q = select(AuditEventRow).where(AuditEventRow.firm_id == self._firm)
        if run_id:
            q = q.where(AuditEventRow.run_id == run_id)
        if actor_id:
            q = q.where(AuditEventRow.actor_id == actor_id)
        if system_only:
            q = q.where(AuditEventRow.actor_type == "system")
        if event:
            q = q.where(AuditEventRow.event == event)
        if ts_from:
            q = q.where(AuditEventRow.ts >= ts_from)
        if ts_to:
            q = q.where(AuditEventRow.ts <= ts_to)
        if before_id is not None:
            q = q.where(AuditEventRow.id < before_id)
        return list(self._s.execute(q.order_by(AuditEventRow.id.desc()).limit(limit)).scalars())

    def recent(self, event: str, limit: int) -> list[AuditEventRow]:
        return self.search(
            run_id=None,
            actor_id=None,
            system_only=False,
            event=event,
            ts_from=None,
            ts_to=None,
            limit=limit,
            before_id=None,
        )
