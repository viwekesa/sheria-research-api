"""Tenant-scoped access to judgment metadata. Every query filters on the firm taken from the
authenticated principal (or, for the engine, from the run's own firm)."""

import uuid

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from .models import CaseRecord


class CaseRepo:
    def __init__(self, session: Session, firm_id: uuid.UUID) -> None:
        self._s, self._firm = session, firm_id

    def add(self, record: CaseRecord) -> None:
        assert record.firm_id == self._firm
        self._s.add(record)

    def exists(self, case_key: str) -> bool:
        q = select(CaseRecord.id).where(
            CaseRecord.firm_id == self._firm, CaseRecord.case_key == case_key
        )
        return self._s.execute(q).first() is not None

    def fingerprint(self) -> tuple[int, int]:
        """(row count, highest id): changes whenever the firm's corpus does (cache key)."""
        q = select(func.count(CaseRecord.id), func.coalesce(func.max(CaseRecord.id), 0)).where(
            CaseRecord.firm_id == self._firm
        )
        count, top = self._s.execute(q).one()
        return int(count), int(top)

    def count_by_court(self) -> list[tuple[str, int]]:
        q = (
            select(CaseRecord.court_code, func.count(CaseRecord.id))
            .where(CaseRecord.firm_id == self._firm)
            .group_by(CaseRecord.court_code)
            .order_by(CaseRecord.court_code)
        )
        return [(code, int(n)) for code, n in self._s.execute(q).all()]

    def count_by_year(self) -> list[tuple[int, int]]:
        q = (
            select(CaseRecord.year, func.count(CaseRecord.id))
            .where(CaseRecord.firm_id == self._firm)
            .group_by(CaseRecord.year)
            .order_by(CaseRecord.year.desc())
        )
        return [(year, int(n)) for year, n in self._s.execute(q).all()]

    def all(self) -> list[CaseRecord]:
        q = select(CaseRecord).where(CaseRecord.firm_id == self._firm).order_by(CaseRecord.id)
        return list(self._s.execute(q).scalars())

    def browse(
        self,
        *,
        court_code: str | None,
        year_from: int | None,
        year_to: int | None,
        limit: int,
        after: tuple[int, str] | None,
    ) -> list[CaseRecord]:
        """Newest year first, then citation key. Keyset-paginated on (year, case_key)."""
        q = select(CaseRecord).where(CaseRecord.firm_id == self._firm)
        if court_code:
            q = q.where(CaseRecord.court_code == court_code)
        if year_from is not None:
            q = q.where(CaseRecord.year >= year_from)
        if year_to is not None:
            q = q.where(CaseRecord.year <= year_to)
        if after:
            year, key = after
            q = q.where(
                or_(
                    CaseRecord.year < year,
                    and_(CaseRecord.year == year, CaseRecord.case_key > key),
                )
            )
        q = q.order_by(CaseRecord.year.desc(), CaseRecord.case_key.asc()).limit(limit)
        return list(self._s.execute(q).scalars())
