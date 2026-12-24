from datetime import datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from app.dispatch.models import AssignmentState
from app.orders.policy import OrderStatus, PaymentStatus


class Ask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_id: UUID | None = None
    question: str = Field(
        min_length=1, max_length=512, validation_alias=AliasChoices("question", "message")
    )


class Reason(StrEnum):
    PAYMENT_PENDING = "PAYMENT_PENDING"
    AWAITING_RESTAURANT_ACCEPTANCE = "AWAITING_RESTAURANT_ACCEPTANCE"
    RESTAURANT_PREPARATION = "RESTAURANT_PREPARATION"
    DISPATCH_SEARCH = "DISPATCH_SEARCH"
    OFFER_TIMEOUT = "OFFER_TIMEOUT"
    RIDER_OFFLINE = "RIDER_OFFLINE"
    HIGH_DEMAND = "HIGH_DEMAND"
    AWAITING_PICKUP = "AWAITING_PICKUP"
    IN_TRANSIT = "IN_TRANSIT"
    DELIVERED = "DELIVERED"
    CANCELLED = "CANCELLED"
    UNKNOWN = "UNKNOWN"


class Evidence(BaseModel):
    status: OrderStatus
    payment_status: PaymentStatus
    observed_at: datetime
    stage_seconds: int
    assigned: bool
    assignment_state: AssignmentState | None = None
    rider_online: bool | None
    rider_last_seen_at: datetime | None
    eta_seconds: int | None
    eta_quality: str
    expired_offers: int = 0
    dispatch_attempts: int = 0
    pending_offer: bool = False
    waiting_orders: int | None = None
    available_slots: int | None = None
    high_pressure: bool = False


class Delay(BaseModel):
    reason: Reason
    operational_stage: Reason
    confirmed_delay: bool
    evidence: Evidence


class Answer(BaseModel):
    answer: str
    order_id: UUID | None = None
    status: OrderStatus | None = None
    eta_seconds: int | None = None
    delay_reason: Reason | None = None
    tools_used: list[str] = Field(default_factory=list)
    grounded: bool = False
    response_mode: Literal["llm_tools", "deterministic_fallback", "clarification"]
    delay: Delay | None = None
    order_version: int | None = None
