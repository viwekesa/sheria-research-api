"""Idempotency-Key support. Callers hold the run row lock (SELECT ... FOR UPDATE), so two
concurrent requests with one key are serialised and the second sees the stored response."""

import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import Any

from kenya_case_research.ports import Clock
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ProblemError
from app.db.models import IdempotencyKey


@dataclass(frozen=True)
class Stored:
    status_code: int
    body: dict[str, Any]


def request_hash(payload: dict[str, Any]) -> str:
    """Hash only redacted/derived values: never anything computed from raw question text."""
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def lookup(
    session: Session, firm_id: uuid.UUID, route: str, key: str, req_hash: str
) -> Stored | None:
    row = session.execute(
        select(IdempotencyKey).where(
            IdempotencyKey.firm_id == firm_id,
            IdempotencyKey.route == route,
            IdempotencyKey.key == key,
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    if row.request_hash != req_hash:
        raise ProblemError(
            "idempotency.key_reuse",
            "Idempotency-Key reused with a different request",
            422,
            "Use a new Idempotency-Key for a different request.",
        )
    return Stored(row.status_code, row.response)


def store(
    session: Session,
    clock: Clock,
    firm_id: uuid.UUID,
    route: str,
    key: str,
    req_hash: str,
    status_code: int,
    body: dict[str, Any],
) -> None:
    session.add(
        IdempotencyKey(
            firm_id=firm_id,
            route=route,
            key=key,
            request_hash=req_hash,
            status_code=status_code,
            response=body,
            created_at=clock.now(),
        )
    )
