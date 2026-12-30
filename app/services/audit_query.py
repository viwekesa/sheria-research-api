"""Compliance read access to the firm's audit trail. Firm-scoped by the token; the trail holds
redacted text and advocates' notes only, never the raw question."""

import uuid
from datetime import UTC, datetime

from kenya_case_research.logs import get_logger
from sqlalchemy.orm import Session

from app.core.auth import Principal
from app.core.cursors import decode_cursor, encode_cursor, invalid_cursor
from app.core.errors import ProblemError
from app.db.audit import AuditRepo
from app.db.models import AuditEventRow
from app.schemas.audit import AuditEventOut, AuditPage

log = get_logger(__name__)
SYSTEM = "system"


def _utc(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)  # a bare timestamp is read as UTC
    return value


class AuditQueryService:
    def __init__(self, session: Session, principal: Principal) -> None:
        self._repo = AuditRepo(session, principal.firm_id)

    def list(
        self,
        *,
        run_id: uuid.UUID | None,
        actor: str | None,
        event: str | None,
        ts_from: datetime | None,
        ts_to: datetime | None,
        limit: int,
        cursor: str | None,
    ) -> AuditPage:
        actor_id, system_only = self._actor(actor)
        before = self._before(cursor)
        rows = self._repo.search(
            run_id=run_id,
            actor_id=actor_id,
            system_only=system_only,
            event=event,
            ts_from=_utc(ts_from),
            ts_to=_utc(ts_to),
            limit=limit + 1,
            before_id=before,
        )
        page = rows[:limit]
        nxt = encode_cursor("a", str(page[-1].id)) if len(rows) > limit else None
        log.info(
            "audit_queried",
            by_run=run_id is not None,
            by_actor=actor is not None,
            by_event=event is not None,
            returned=len(page),
        )
        return AuditPage(items=[_out(r) for r in page], next_cursor=nxt)

    @staticmethod
    def _actor(actor: str | None) -> tuple[uuid.UUID | None, bool]:
        if actor is None:
            return None, False
        if actor == SYSTEM:
            return None, True
        try:
            return uuid.UUID(actor), False
        except ValueError as e:
            raise invalid_filter() from e

    @staticmethod
    def _before(cursor: str | None) -> int | None:
        if not cursor:
            return None
        value = decode_cursor(cursor, "a")
        if not value.isdigit() or int(value) > 2**63 - 1:
            raise invalid_cursor()
        return int(value)


def invalid_filter() -> ProblemError:
    return ProblemError(
        "request.validation", "Invalid filter", 422, "`actor` must be a user id or `system`."
    )


def _out(r: AuditEventRow) -> AuditEventOut:
    return AuditEventOut(
        id=r.id,
        ts=r.ts,
        actor=str(r.actor_id) if r.actor_id else SYSTEM,
        run_id=r.run_id,
        event=r.event,
        detail=r.detail,
    )
