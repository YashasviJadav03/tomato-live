from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from geoalchemy2 import Geometry
from sqlalchemy import Select, and_, bindparam, cast, func, select, true
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from app.actors.models import Actor, ActorRole, RestaurantProfile
from app.core.config import Settings
from app.core.geography import Coordinates
from app.dispatch.eligibility import ACTIVE_ASSIGNMENTS
from app.dispatch.models import AssignmentState, DeliveryAssignment
from app.dispatch.routes import read_route
from app.locations.models import RiderLocation
from app.locations.service import FRESH_FOR
from app.orders.models import Order, OrderEvent
from app.orders.policy import OrderStatus
from app.tracking.eta import estimate_eta
from app.tracking.schemas import TrackingChange, TrackingSnapshot

TERMINAL = {OrderStatus.DELIVERED, OrderStatus.CANCELLED}


@dataclass(frozen=True, slots=True)
class TrackingUpdate:
    snapshot: TrackingSnapshot
    changes: list[tuple[Literal["status", "assignment"], TrackingChange]]
    reset: bool


def public_change(
    event: OrderEvent,
) -> tuple[Literal["status", "assignment"], TrackingChange] | None:
    assignment: AssignmentState | None
    if event.event_type == "dispatch.offer_accepted":
        kind: Literal["status", "assignment"] = "assignment"
        status = OrderStatus.READY
        assignment = AssignmentState.ACTIVE
    elif event.event_type in {"order.placed", "order.status_changed"}:
        kind = "status"
        status = OrderStatus(event.payload["status"])
        value = event.payload.get("assignment_state")
        assignment = AssignmentState(value) if value is not None else None
    else:
        return None
    return kind, TrackingChange(
        order_id=event.order_id,
        status=status,
        assignment_state=assignment,
        order_version=event.version,
        occurred_at=event.occurred_at,
    )


def snapshot_query(
    *, allow_inactive_customer: bool = False
) -> Select[
    tuple[
        Order,
        DeliveryAssignment,
        datetime,
        int,
        float,
        float,
        float,
        float,
        float,
        float,
        datetime,
        int,
    ]
]:
    # Query coordinates only for the assigned rider while the order is in fulfillment.
    rider = aliased(Actor)
    assignment = DeliveryAssignment
    latest = (
        select(assignment.id)
        .where(assignment.order_id == Order.id)
        .order_by(assignment.accepted_at.desc(), assignment.id)
        .limit(1)
        .correlate(Order)
        .scalar_subquery()
    )
    peer = aliased(DeliveryAssignment)
    active_count = (
        select(func.count(peer.id))
        .where(peer.rider_id == assignment.rider_id, peer.state.in_(ACTIVE_ASSIGNMENTS))
        .correlate(assignment)
        .scalar_subquery()
    )
    point = cast(RiderLocation.position, Geometry("POINT", srid=4326))
    pickup = cast(RestaurantProfile.pickup_location, Geometry("POINT", srid=4326))
    destination = cast(Order.delivery_location, Geometry("POINT", srid=4326))
    return (
        select(
            Order,
            assignment,
            RiderLocation.last_seen_at,
            RiderLocation.revision,
            func.ST_Y(point),
            func.ST_X(point),
            func.ST_Y(pickup),
            func.ST_X(pickup),
            func.ST_Y(destination),
            func.ST_X(destination),
            func.statement_timestamp(),
            active_count,
        )
        .select_from(Order)
        .join(Actor, Actor.id == Order.customer_id)
        .join(RestaurantProfile, RestaurantProfile.actor_id == Order.restaurant_id)
        .outerjoin(assignment, assignment.id == latest)
        .outerjoin(
            rider,
            and_(rider.id == assignment.rider_id, rider.is_active, rider.role == ActorRole.RIDER),
        )
        .outerjoin(
            RiderLocation,
            and_(
                RiderLocation.rider_id == rider.id,
                assignment.state.in_(ACTIVE_ASSIGNMENTS),
                Order.status.in_((OrderStatus.READY, OrderStatus.PICKED_UP)),
            ),
        )
        .where(
            Order.id == bindparam("order_id"),
            Actor.id == bindparam("customer_id"),
            true() if allow_inactive_customer else Actor.is_active,
            Actor.role == ActorRole.CUSTOMER,
        )
    )


SNAPSHOT_QUERY = snapshot_query()
ADMIN_SNAPSHOT_QUERY = snapshot_query(allow_inactive_customer=True)


async def read_update(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    order_id: UUID,
    customer_id: UUID,
    after: int | None,
) -> TrackingUpdate | None:
    async with sessions() as session:
        return await read_session_update(session, settings, order_id, customer_id, after)


async def read_session_update(
    session: AsyncSession,
    settings: Settings,
    order_id: UUID,
    customer_id: UUID,
    after: int | None,
    *,
    allow_inactive_customer: bool = False,
) -> TrackingUpdate | None:
    row = (
        await session.execute(
            ADMIN_SNAPSHOT_QUERY if allow_inactive_customer else SNAPSHOT_QUERY,
            {"order_id": order_id, "customer_id": customer_id},
        )
    ).one_or_none()
    if row is None:
        return None
    (
        order,
        assigned,
        seen,
        revision,
        lat,
        lng,
        pickup_lat,
        pickup_lng,
        destination_lat,
        destination_lng,
        now,
        assignment_count,
    ) = row._tuple()
    tracked = (
        assigned is not None
        and assigned.state in ACTIVE_ASSIGNMENTS
        and order.status in {OrderStatus.READY, OrderStatus.PICKED_UP}
    )
    online = seen is not None and seen > now - FRESH_FOR
    location = Coordinates(lat=lat, lng=lng) if tracked and online else None
    eta = estimate_eta(
        settings,
        order.status,
        location,
        Coordinates(lat=pickup_lat, lng=pickup_lng),
        Coordinates(lat=destination_lat, lng=destination_lng),
    )
    if (
        settings.enable_route_batching
        and tracked
        and location is not None
        and assignment_count == 2
    ):
        route = await read_route(session, settings, assigned.rider_id, pair_only=True)
        if route.classification == "BATCHED":
            eta = route.eta_seconds.get(order.id, eta)
    snapshot = TrackingSnapshot(
        order_id=order.id,
        status=order.status,
        assignment_state=assigned.state if assigned is not None else None,
        rider_id=assigned.rider_id if tracked else None,
        location=location,
        location_timestamp=seen if tracked else None,
        location_revision=revision if tracked else None,
        rider_online=online if tracked else None,
        eta_seconds=eta,
        eta_quality=(
            "complete"
            if order.status is OrderStatus.DELIVERED
            else "estimated"
            if eta is not None
            else "unavailable"
        ),
        order_version=order.version,
        observed_at=now,
    )
    reset = after is not None and not 0 <= order.version - after <= settings.tracking_replay_limit
    changes: list[tuple[Literal["status", "assignment"], TrackingChange]] = []
    if after is not None and not reset and after < order.version:
        # The snapshot's version caps reads even if another transaction commits now.
        events = (
            await session.scalars(
                select(OrderEvent)
                .where(
                    OrderEvent.order_id == order_id,
                    OrderEvent.version > after,
                    OrderEvent.version <= order.version,
                )
                .order_by(OrderEvent.version)
                .limit(settings.tracking_replay_limit)
            )
        ).all()
        changes = [change for event in events if (change := public_change(event)) is not None]
    return TrackingUpdate(snapshot, changes, reset)
