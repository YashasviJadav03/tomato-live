from datetime import datetime
from typing import Literal

from geoalchemy2.elements import WKBElement, WKTElement
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.actors.models import Actor, ActorRole, RestaurantProfile, RiderProfile
from app.core.config import Settings
from app.dispatch.eligibility import ACTIVE_ASSIGNMENTS, occupied_slots, valid_pending_offer
from app.dispatch.models import DeliveryAssignment, RiderOffer
from app.locations.models import RiderLocation
from app.locations.service import fresh_at
from app.orders.models import Order
from app.orders.policy import OrderStatus, PaymentStatus

Level = Literal["NORMAL", "ELEVATED", "HIGH"]


class Pressure(BaseModel):
    waiting_orders: int
    available_slots: int
    demand_to_supply_ratio: float | None
    zero_supply: bool
    surge_level: Level
    effective_radius_meters: float
    retry_seconds: float
    observed_at: datetime


def classify_pressure(settings: Settings, demand: int, supply: int, now: datetime) -> Pressure:
    level: Level = "NORMAL"
    multiplier = retry_multiplier = 1.0
    if demand > supply:
        if demand > 2 * supply:
            level, multiplier, retry_multiplier = "HIGH", 2.0, 0.5
        else:
            level, multiplier, retry_multiplier = "ELEVATED", 1.5, 0.75
    radius = settings.dispatch_radius_meters
    retry = settings.dispatch_retry_seconds
    if settings.enable_surge_dispatch:
        radius = min(radius * multiplier, max(radius, settings.surge_max_radius_meters))
        retry = max(0.5, retry * retry_multiplier)
    return Pressure(
        waiting_orders=demand,
        available_slots=supply,
        demand_to_supply_ratio=demand / supply if supply else None,
        zero_supply=supply == 0,
        surge_level=level,
        effective_radius_meters=radius,
        retry_seconds=retry,
        observed_at=now,
    )


async def measure_pressure(
    session: AsyncSession, settings: Settings, center: WKBElement | WKTElement
) -> Pressure:
    """One SQL statement, geographic index filters before capacity aggregation."""
    point = (
        func.ST_GeogFromText(center.as_ewkt().data)
        if isinstance(center, WKTElement)
        else func.ST_GeogFromWKB(bytes.fromhex(center.desc))
    )
    reference = func.statement_timestamp()
    radius = settings.dispatch_radius_meters
    demand = (
        select(func.count(Order.id))
        .select_from(RestaurantProfile)
        .join(Order, Order.restaurant_id == RestaurantProfile.actor_id)
        .where(
            func.ST_DWithin(RestaurantProfile.pickup_location, point, radius, True),
            Order.status == OrderStatus.READY,
            Order.payment_status == PaymentStatus.SUCCEEDED,
            ~select(DeliveryAssignment.id)
            .where(
                DeliveryAssignment.order_id == Order.id,
                DeliveryAssignment.state.in_(ACTIVE_ASSIGNMENTS),
            )
            .exists(),
            ~select(RiderOffer.id)
            .where(RiderOffer.order_id == Order.id, valid_pending_offer(reference))
            .exists(),
        )
        .scalar_subquery()
    )
    supply = (
        select(
            func.coalesce(
                func.sum(
                    func.greatest(
                        0,
                        RiderProfile.capacity
                        - occupied_slots(RiderProfile.actor_id.expression, reference),
                    )
                ),
                0,
            )
        )
        .select_from(RiderLocation)
        .join(RiderProfile, RiderProfile.actor_id == RiderLocation.rider_id)
        .join(Actor, Actor.id == RiderProfile.actor_id)
        .where(
            Actor.is_active,
            Actor.role == ActorRole.RIDER,
            fresh_at(reference),
            func.ST_DWithin(RiderLocation.position, point, radius, True),
        )
        .scalar_subquery()
    )
    waiting, slots, now = (await session.execute(select(demand, supply, reference))).one()
    return classify_pressure(settings, int(waiting), int(slots), now)
