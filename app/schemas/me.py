from uuid import UUID

from pydantic import BaseModel

from app.core.auth import Role


class FirmOut(BaseModel):
    id: UUID
    name: str


class MeResponse(BaseModel):
    id: UUID
    name: str
    role: Role
    firm: FirmOut
