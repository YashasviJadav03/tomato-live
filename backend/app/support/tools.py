from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.actors.models import Actor, ActorRole, RestaurantProfile
from app.auth.dependencies import require_resource_access
from app.core.config import Settings
from app.core.errors import PublicError
from app.dispatch.models import OfferStatus, RiderOffer
from app.dispatch.pressure import measure_pressure
from app.orders.models import DispatchJob, Order, OrderEvent
from app.orders.policy import OrderStatus
from app.support.classification import classify
from app.support.schemas import Delay, Evidence
from app.tracking.service import read_session_update

TOOLS = {
    "get_order_details": "Read current order and payment status and lifecycle timestamps.",
    "get_order_timeline": "Read bounded order lifecycle and dispatch offer history.",
    "get_rider_location": "Read assignment and GPS freshness, not coordinates.",
    "get_delivery_eta": "Read the existing tracking ETA and its quality.",
    "get_delay_reason": "Read operational classification and supporting evidence.",
}
TIMELINE_EVENTS = (
    "order.placed",
    "order.status_changed",
    "payment.succeeded",
    "dispatch.offer_created",
    "dispatch.offer_accepted",
    "dispatch.offer_expired",
    "dispatch.offer_revoked",
)


class ToolArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


@dataclass
class ToolContext:
    order_id: UUID
    order_version: int
    delay: Delay
    facts: dict[str, dict[str, object]]
    used: list[str] = field(default_factory=list)

    def invoke(self, name: str, arguments: str = "{}") -> dict[str, object]:
        if name not in TOOLS:
            raise ValueError("Unknown tool")
        ToolArguments.model_validate_json(arguments)
        result = self.facts[name]
        self.used.append(name)
        return result


def iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


async def load_context(
    session: AsyncSession, settings: Settings, actor: Actor, order_id: UUID
) -> ToolContext:
    order = await session.get(Order, order_id)
    if order is None:
        raise PublicError(404, "NOT_FOUND", "Resource not found")
    require_resource_access(
        actor,
        owner_id=order.customer_id,
        owner_role=ActorRole.CUSTOMER,
        additional_roles=(ActorRole.ADMIN,),
    )
    update = await read_session_update(
        session,
        settings,
        order.id,
        order.customer_id,
        None,
        allow_inactive_customer=actor.role is ActorRole.ADMIN,
    )
    if update is None:
        raise PublicError(404, "NOT_FOUND", "Resource not found")
    snap = update.snapshot
    now = snap.observed_at
    start = (
        order.delivered_at
        or order.cancelled_at
        or order.picked_up_at
        or order.ready_at
        or order.accepted_at
        or order.created_at
    )
    expired_filter = or_(
        RiderOffer.status == OfferStatus.EXPIRED,
        (RiderOffer.status == OfferStatus.PENDING) & (RiderOffer.expires_at <= now),
    )
    expired, pending = (
        await session.execute(
            select(
                func.count().filter(expired_filter),
                func.count().filter(
                    RiderOffer.status == OfferStatus.PENDING, RiderOffer.expires_at > now
                ),
            ).where(RiderOffer.order_id == order.id)
        )
    ).one()
    attempts = await session.scalar(
        select(DispatchJob.attempts).where(DispatchJob.order_id == order.id)
    )
    pressure = None
    if order.status is OrderStatus.READY and snap.rider_id is None:
        restaurant = await session.get(RestaurantProfile, order.restaurant_id)
        if restaurant is not None:
            pressure = await measure_pressure(session, settings, restaurant.pickup_location)
    evidence = Evidence(
        status=snap.status,
        payment_status=order.payment_status,
        observed_at=now,
        stage_seconds=max(0, int((now - start).total_seconds())),
        assigned=snap.rider_id is not None,
        assignment_state=snap.assignment_state,
        rider_online=snap.rider_online,
        rider_last_seen_at=snap.location_timestamp,
        eta_seconds=snap.eta_seconds,
        eta_quality=snap.eta_quality,
        expired_offers=int(expired),
        pending_offer=bool(pending),
        dispatch_attempts=attempts or 0,
        waiting_orders=pressure.waiting_orders if pressure else None,
        available_slots=pressure.available_slots if pressure else None,
        high_pressure=pressure is not None and pressure.surge_level == "HIGH",
    )
    delay = classify(evidence, settings.support_dispatch_delay_seconds)
    history = (
        await session.execute(
            select(
                OrderEvent.event_type, OrderEvent.occurred_at, OrderEvent.payload["status"].astext
            )
            .where(OrderEvent.order_id == order.id, OrderEvent.event_type.in_(TIMELINE_EVENTS))
            .order_by(OrderEvent.version.desc())
            .limit(20)
        )
    ).all()
    offers = (
        await session.scalars(
            select(RiderOffer)
            .where(RiderOffer.order_id == order.id)
            .order_by(RiderOffer.created_at.desc(), RiderOffer.id)
            .limit(20)
        )
    ).all()
    facts: dict[str, dict[str, object]] = {
        "get_order_details": {
            "status": snap.status.value,
            "payment_status": order.payment_status.value,
            "assigned": evidence.assigned,
            "assignment_state": evidence.assignment_state,
            "created_at": iso(order.created_at),
            "accepted_at": iso(order.accepted_at),
            "ready_at": iso(order.ready_at),
            "picked_up_at": iso(order.picked_up_at),
            "delivered_at": iso(order.delivered_at),
            "cancelled_at": iso(order.cancelled_at),
        },
        "get_order_timeline": {
            "events": [
                {"type": kind, "at": iso(occurred_at), "status": status}
                for kind, occurred_at, status in history
            ],
            "offers": [{"status": o.status.value, "expires_at": iso(o.expires_at)} for o in offers],
            "expired_offers": evidence.expired_offers,
            "dispatch_attempts": evidence.dispatch_attempts,
        },
        "get_rider_location": {
            "assigned": evidence.assigned,
            "online": evidence.rider_online,
            "last_seen_at": iso(evidence.rider_last_seen_at),
        },
        "get_delivery_eta": {
            "eta_seconds": snap.eta_seconds,
            "quality": snap.eta_quality,
            "observed_at": iso(now),
            "source": "tracking_snapshot",
        },
        "get_delay_reason": delay.model_dump(mode="json"),
    }
    return ToolContext(order.id, snap.order_version, delay, facts)
