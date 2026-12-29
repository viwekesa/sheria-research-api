"""Run persistence. `RunRepo` is tenant-scoped: every query filters on the firm and owner
taken from the authenticated principal. `SystemRunStore` is for internal workers only."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CursorResult, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from .models import Firm, RunRecord, User


class StaleRunState(Exception):
    """The run changed (cancelled, expired, advanced elsewhere) since it was loaded."""


def ensure_principal(
    session: Session,
    *,
    firm_id: uuid.UUID,
    firm_name: str,
    user_id: uuid.UUID,
    user_name: str,
    role: str,
) -> bool:
    """Provision the firm and user on first sight. Returns False if the user id already
    belongs to a different firm (fail closed)."""
    session.execute(
        pg_insert(Firm)
        .values(id=firm_id, name=firm_name)
        .on_conflict_do_nothing(index_elements=["id"])
    )
    session.execute(
        pg_insert(User)
        .values(id=user_id, firm_id=firm_id, name=user_name, role=role)
        .on_conflict_do_nothing(index_elements=["id"])
    )
    owner = session.execute(select(User.firm_id).where(User.id == user_id)).scalar_one()
    return owner == firm_id


class RunRepo:
    def __init__(self, session: Session, firm_id: uuid.UUID, user_id: uuid.UUID) -> None:
        self._s, self._firm, self._user = session, firm_id, user_id

    def add(self, run: RunRecord) -> None:
        assert run.firm_id == self._firm and run.created_by == self._user
        self._s.add(run)

    def get(self, run_id: uuid.UUID, *, lock: bool = False) -> RunRecord | None:
        q = select(RunRecord).where(
            RunRecord.id == run_id,
            RunRecord.firm_id == self._firm,
            RunRecord.created_by == self._user,
        )
        return self._s.execute(q.with_for_update() if lock else q).scalar_one_or_none()

    def list(
        self,
        *,
        status: str | None,
        matter_ref: str | None,
        created_from: datetime | None,
        created_to: datetime | None,
        limit: int,
        after: tuple[datetime, uuid.UUID] | None,
    ) -> list[RunRecord]:
        q = select(RunRecord).where(
            RunRecord.firm_id == self._firm, RunRecord.created_by == self._user
        )
        if status:
            q = q.where(RunRecord.status == status)
        if matter_ref:
            q = q.where(RunRecord.matter_ref == matter_ref)
        if created_from:
            q = q.where(RunRecord.created_at >= created_from)
        if created_to:
            q = q.where(RunRecord.created_at <= created_to)
        if after:
            q = q.where(tuple_(RunRecord.created_at, RunRecord.id) < tuple_(*after))
        q = q.order_by(RunRecord.created_at.desc(), RunRecord.id.desc()).limit(limit)
        return list(self._s.execute(q).scalars())


class SystemRunStore:
    """Lease-based access for background workers. Callers only pass ids that came from
    trusted internal sources; writes are still filtered by the run's own firm_id."""

    def __init__(self, session: Session) -> None:
        self._s = session

    def claim(
        self, run_id: uuid.UUID, worker: str, now: datetime, until: datetime
    ) -> tuple[uuid.UUID, int, dict[str, Any]] | None:
        q = (
            update(RunRecord)
            .where(
                RunRecord.id == run_id,
                RunRecord.status == "running",
                RunRecord.state.is_not(None),
                (RunRecord.lease_until.is_(None)) | (RunRecord.lease_until < now),
            )
            .values(locked_by=worker, lease_until=until)
            .returning(RunRecord.firm_id, RunRecord.version, RunRecord.state)
        )
        row = self._s.execute(q).one_or_none()
        if row is None or row.state is None:
            return None
        return row.firm_id, row.version, row.state

    def save_state(
        self,
        run_id: uuid.UUID,
        firm_id: uuid.UUID,
        expected_version: int,
        *,
        state: dict[str, Any],
        status: str,
        expires_at: datetime | None,
        failure_reason: str | None,
        lease_until: datetime | None,
        now: datetime,
        note: dict[str, Any] | None = None,
    ) -> int:
        """`lease_until=None` releases the lease: the run is waiting on a human or finished,
        so whoever resumes it must be able to claim it straight away."""
        q = (
            update(RunRecord)
            .where(
                RunRecord.id == run_id,
                RunRecord.firm_id == firm_id,
                RunRecord.version == expected_version,
            )
            .values(
                state=state,
                status=status,
                expires_at=expires_at,
                failure_reason=failure_reason,
                lease_until=lease_until,
                version=expected_version + 1,
                updated_at=now,
                **({"locked_by": None} if lease_until is None else {}),
                **({"note": note} if note is not None else {}),
            )
        )
        result: CursorResult[Any] = self._s.execute(q)  # type: ignore[assignment]
        if result.rowcount != 1:
            raise StaleRunState(str(run_id))
        return expected_version + 1

    def release(self, run_id: uuid.UUID, worker: str) -> None:
        self._s.execute(
            update(RunRecord)
            .where(RunRecord.id == run_id, RunRecord.locked_by == worker)
            .values(locked_by=None, lease_until=None)
        )

    def stuck_ids(self, now: datetime) -> list[uuid.UUID]:
        q = select(RunRecord.id).where(
            RunRecord.status == "running",
            RunRecord.state.is_not(None),
            (RunRecord.lease_until.is_(None)) | (RunRecord.lease_until < now),
        )
        return list(self._s.execute(q).scalars())

    def overdue_ids(self, status: str, now: datetime) -> list[uuid.UUID]:
        q = select(RunRecord.id).where(
            RunRecord.status == status,
            RunRecord.expires_at.is_not(None),
            RunRecord.expires_at <= now,
        )
        return list(self._s.execute(q).scalars())

    def lock(self, run_id: uuid.UUID) -> RunRecord | None:
        q = select(RunRecord).where(RunRecord.id == run_id).with_for_update()
        return self._s.execute(q).scalar_one_or_none()
