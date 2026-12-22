from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from app.core.geography import Coordinates
from app.dispatch.models import AssignmentState
from app.orders.policy import OrderStatus


class TrackingSnapshot(BaseModel):
    order_id: UUID
    status: OrderStatus
    assignment_state: AssignmentState | None = None
    rider_id: UUID | None = None
    location: Coordinates | None = None
    location_timestamp: datetime | None = None
    location_revision: int | None = None
    rider_online: bool | None = None
    eta_seconds: int | None = None
    eta_quality: Literal["estimated", "complete", "unavailable"] = "unavailable"
    order_version: int
    observed_at: datetime


class TrackingChange(BaseModel):
    order_id: UUID
    status: OrderStatus
    assignment_state: AssignmentState | None = None
    order_version: int
    occurred_at: datetime
