from datetime import datetime
from hashlib import sha256
from json import dumps
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.core.geography import Coordinates
from app.dispatch.models import AssignmentState
from app.orders.policy import MAX_AMOUNT, MAX_QUANTITY, OrderStatus, PaymentStatus

MinorAmount = Annotated[int, Field(strict=True, gt=0, le=MAX_AMOUNT)]


class ItemInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    quantity: Annotated[int, Field(strict=True, gt=0, le=MAX_QUANTITY)]
    unit_price: MinorAmount


class CreateOrder(BaseModel):
    model_config = ConfigDict(extra="forbid")

    restaurant_id: UUID
    delivery_location: Coordinates
    items: Annotated[list[ItemInput], Field(min_length=1, max_length=100)] | None = None
    total: MinorAmount | None = None
    currency: Literal["INR"] = "INR"

    @model_validator(mode="after")
    def validate_total(self) -> Self:
        calculated = sum(item.quantity * item.unit_price for item in self.items or [])
        if self.items is not None:
            if calculated > MAX_AMOUNT:
                raise ValueError("Calculated total exceeds the order limit")
            if self.total is not None and self.total != calculated:
                raise ValueError("Provided total differs from the item total")
            self.total = calculated
        elif self.total is None:
            raise ValueError("Provide items or a total")
        return self


def fingerprint(order: CreateOrder) -> str:
    normalized = order.model_dump(mode="json")
    normalized["delivery_location"] = {
        "lat": order.delivery_location.lat + 0.0,
        "lng": order.delivery_location.lng + 0.0,
    }
    encoded = dumps(normalized, sort_keys=True, separators=(",", ":")).encode()
    return sha256(encoded).hexdigest()


class StatusChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: OrderStatus
    reason: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
        | None
    ) = None

    @model_validator(mode="after")
    def validate_reason(self) -> Self:
        if self.reason is not None and self.status is not OrderStatus.CANCELLED:
            raise ValueError("A reason is only accepted for cancellation")
        return self


class CreatedOrder(BaseModel):
    id: UUID
    status: OrderStatus
    payment_status: PaymentStatus
    total: int
    currency: str
    restaurant_id: UUID
    created_at: datetime


class OrderState(CreatedOrder):
    model_config = ConfigDict(from_attributes=True)

    updated_at: datetime
    accepted_at: datetime | None
    ready_at: datetime | None
    picked_up_at: datetime | None
    delivered_at: datetime | None
    cancelled_at: datetime | None
    cancellation_reason: str | None
    refund_review_required: bool


class ItemView(ItemInput):
    model_config = ConfigDict(from_attributes=True)


class AssignmentView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    rider_id: UUID
    state: AssignmentState
    accepted_at: datetime


class OrderView(OrderState):
    assignment: AssignmentView | None = None
    pickup_location: Coordinates | None = None
    delivery_location: Coordinates | None = None
    items: list[ItemView]
