"""Data shapes for internal booking operations."""
from datetime import date, datetime
from uuid import UUID

from pydantic import BaseModel, AwareDatetime, Field


class AvailabilityQuery(BaseModel):
    service_id: int = Field(gt=0)
    day: date


class SlotView(BaseModel):
    starts_at: AwareDatetime
    ends_at: AwareDatetime


class BookingRequest(BaseModel):
    client_id: int = Field(gt=0)
    service_id: int = Field(gt=0)
    starts_at: AwareDatetime
    request_key: UUID
    comment: str | None = Field(default=None, max_length=1000)
