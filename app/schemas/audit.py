from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field


class AuditEventOut(BaseModel):
    id: int = Field(description="Sequential, newest first; not a UUID")
    ts: datetime
    actor: str = Field(description="The user's id, or `system` for background work")
    run_id: UUID | None
    event: str
    detail: dict[str, Any]


class AuditPage(BaseModel):
    items: list[AuditEventOut]
    next_cursor: str | None
