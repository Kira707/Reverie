"""Account review and editing contracts for private memory."""

import uuid
from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

MemoryScope = Literal["user", "project"]


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


# SQLite drops timezone information when loading DateTime(timezone=True).
MemoryTimestamp = Annotated[datetime, AfterValidator(_utc)]


class MemoryEntryOut(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID | None
    scope: MemoryScope
    status: Literal["active", "paused"]
    content: str
    version: int
    created_at: MemoryTimestamp
    updated_at: MemoryTimestamp


class MemoryProposalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    session_id: uuid.UUID | None
    turn_id: str
    scope: MemoryScope
    project_id: uuid.UUID | None
    content: str
    origin: Literal["tool", "background"]
    created_at: MemoryTimestamp


class MemoryOut(BaseModel):
    entries: list[MemoryEntryOut]
    pending: list[MemoryProposalOut]


class MemoryReview(BaseModel):
    action: Literal["remember", "ignore"]


class MemoryUpdate(BaseModel):
    version: int = Field(ge=1)
    content: str | None = Field(default=None, min_length=1, max_length=320)
    status: Literal["active", "paused", "forgotten"] | None = None
