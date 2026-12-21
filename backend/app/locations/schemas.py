from datetime import UTC, datetime
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, field_validator

from app.core.geography import Coordinates


class LocationPing(Coordinates):
    recorded_at: AwareDatetime | None = None

    @field_validator("recorded_at", mode="before")
    @classmethod
    def require_timestamp_text(cls, value: object) -> object:
        if value is not None and not isinstance(value, str):
            raise ValueError("recorded_at must be an ISO 8601 timestamp")
        if isinstance(value, str) and (len(value) < 11 or value[10] not in ("T", " ")):
            raise ValueError("recorded_at must be an ISO 8601 timestamp")
        return value

    @field_validator("recorded_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime | None) -> datetime | None:
        return value.astimezone(UTC) if value is not None else None


class LocationResult(BaseModel):
    rider_id: UUID
    accepted: bool
    last_seen_at: datetime
    revision: int
