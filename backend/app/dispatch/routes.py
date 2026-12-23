from uuid import UUID

from geoalchemy2 import Geometry
from sqlalchemy import func, literal, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.actors.models import RestaurantProfile
from app.core.config import Settings
from app.core.geography import Coordinates
from app.dispatch.eligibility import ACTIVE_ASSIGNMENTS, valid_pending_offer
from app.dispatch.models import AssignmentState, DeliveryAssignment, RiderOffer
from app.dispatch.routing import Commitment, RoutePlan, plan_route
from app.locations.models import RiderLocation
from app.locations.service import FRESH_FOR
from app.orders.models import Order
from app.orders.policy import OrderStatus, PaymentStatus


async def read_route(
    session: AsyncSession,
    settings: Settings,
    rider_id: UUID,
    *,
    provisional: bool = False,
    pair_only: bool = False,
) -> RoutePlan:
    """Read one authoritative projection, with no additional order row locks."""
    accepted = select(
        DeliveryAssignment.order_id.label("order_id"),
        (DeliveryAssignment.state == AssignmentState.PICKED_UP).label("picked_up"),
        DeliveryAssignment.accepted_at.label("committed_at"),
        literal(0).label("priority"),
    ).where(
        DeliveryAssignment.rider_id == rider_id,
        DeliveryAssignment.state.in_(ACTIVE_ASSIGNMENTS),
    )
    if provisional:
        pending = select(
            RiderOffer.order_id,
            literal(False),
            RiderOffer.created_at,
            literal(1),
        ).where(
            RiderOffer.rider_id == rider_id,
            valid_pending_offer(func.statement_timestamp()),
        )
        commitments = union_all(accepted, pending).subquery()
    else:
        commitments = accepted.subquery()
    pickup = RestaurantProfile.pickup_location.cast(Geometry("POINT", srid=4326))
    destination = Order.delivery_location.cast(Geometry("POINT", srid=4326))
    position = RiderLocation.position.cast(Geometry("POINT", srid=4326))
    query = (
        select(
            commitments.c.order_id,
            commitments.c.picked_up,
            func.ST_Y(pickup),
            func.ST_X(pickup),
            func.ST_Y(destination),
            func.ST_X(destination),
            func.ST_Y(position),
            func.ST_X(position),
            RiderLocation.last_seen_at,
            func.statement_timestamp(),
        )
        .select_from(commitments)
        .join(Order, Order.id == commitments.c.order_id)
        .join(RestaurantProfile, RestaurantProfile.actor_id == Order.restaurant_id)
        .outerjoin(RiderLocation, RiderLocation.rider_id == rider_id)
        .where(
            Order.status.in_((OrderStatus.READY, OrderStatus.PICKED_UP)),
            Order.payment_status == PaymentStatus.SUCCEEDED,
        )
        .order_by(commitments.c.priority, commitments.c.committed_at, commitments.c.order_id)
    )
    if pair_only or provisional:
        query = query.limit(3)
    rows = (await session.execute(query)).all()
    active = []
    location = None
    for order_id, picked_up, pl, pn, dl, dn, rl, rn, seen, now in rows:
        active.append(
            Commitment(
                order_id,
                Coordinates(lat=pl, lng=pn),
                Coordinates(lat=dl, lng=dn),
                picked_up,
            )
        )
        if seen is not None and seen > now - FRESH_FOR:
            location = Coordinates(lat=rl, lng=rn)
    return plan_route(settings, location, active)
