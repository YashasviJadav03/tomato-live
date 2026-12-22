from datetime import UTC, datetime
from http import HTTPStatus
from uuid import UUID, uuid4

from geoalchemy2 import Geometry
from sqlalchemy import cast, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.actors.models import Actor, ActorRole, RestaurantProfile
from app.auth.dependencies import authentication_error, require_owner
from app.core.errors import PublicError
from app.core.geography import Coordinates, geography_point
from app.dispatch.eligibility import lock_rider, rider_account_active
from app.dispatch.models import AssignmentState, DeliveryAssignment
from app.dispatch.queue import db_time
from app.orders.models import (
    DispatchJob,
    Order,
    OrderEvent,
    OrderIdempotency,
    OrderItem,
    OrderStatusHistory,
)
from app.orders.policy import OrderStatus, PaymentStatus, validate_transition
from app.orders.schemas import (
    AssignmentView,
    CreatedOrder,
    CreateOrder,
    ItemView,
    OrderState,
    OrderView,
    StatusChange,
    fingerprint,
)


async def create_order(
    sessions: async_sessionmaker[AsyncSession], actor: Actor, key: str, request: CreateOrder
) -> tuple[CreatedOrder, int]:
    now = datetime.now(UTC)
    total = request.total
    assert total is not None  # Normalized by CreateOrder.
    original = CreatedOrder(
        id=uuid4(),
        restaurant_id=request.restaurant_id,
        status=OrderStatus.PLACED,
        payment_status=PaymentStatus.PENDING,
        total=total,
        currency=request.currency,
        created_at=now,
    )
    request_fingerprint = fingerprint(request)
    async with sessions.begin() as session:
        # The deferred order FK lets the unique reservation own the race before any order insert.
        reserved = await session.scalar(
            insert(OrderIdempotency)
            .values(
                customer_id=actor.id,
                idempotency_key=key,
                fingerprint=request_fingerprint,
                response_status=HTTPStatus.CREATED,
                response_snapshot=original.model_dump(mode="json"),
                order_id=original.id,
            )
            .on_conflict_do_nothing(index_elements=["customer_id", "idempotency_key"])
            .returning(OrderIdempotency.order_id)
        )
        if reserved is None:
            existing = await session.get_one(OrderIdempotency, (actor.id, key))
            if existing.fingerprint != request_fingerprint:
                raise PublicError(
                    409, "IDEMPOTENCY_CONFLICT", "Key was used with a different order"
                )
            return CreatedOrder.model_validate(existing.response_snapshot), existing.response_status

        restaurant = await session.scalar(
            select(RestaurantProfile.actor_id)
            .join(Actor, Actor.id == RestaurantProfile.actor_id)
            .where(
                RestaurantProfile.actor_id == request.restaurant_id,
                Actor.role == ActorRole.RESTAURANT,
                Actor.is_active,
            )
        )
        if restaurant is None:
            raise PublicError(404, "RESTAURANT_NOT_FOUND", "Active restaurant not found")

        order = Order(
            **original.model_dump(),
            customer_id=actor.id,
            updated_at=now,
            version=1,
            delivery_location=geography_point(
                lat=request.delivery_location.lat, lng=request.delivery_location.lng
            ),
        )
        session.add(order)
        await session.flush()
        session.add_all(
            [
                OrderItem(order_id=order.id, position=position, **item.model_dump())
                for position, item in enumerate(request.items or [])
            ]
        )
        record_status(session, order, None, actor.id, now)
    return original, HTTPStatus.CREATED


def record_status(
    session: AsyncSession,
    order: Order,
    previous: OrderStatus | None,
    actor_id: UUID,
    now: datetime,
    *,
    assignment: DeliveryAssignment | None = None,
) -> None:
    session.add(
        OrderStatusHistory(
            order_id=order.id,
            version=order.version,
            previous_status=previous,
            new_status=order.status,
            actor_id=actor_id,
            occurred_at=now,
            reason=order.cancellation_reason,
        )
    )
    session.add(
        OrderEvent(
            order_id=order.id,
            version=order.version,
            occurred_at=now,
            event_type="order.placed" if previous is None else "order.status_changed",
            payload={
                "status": order.status.value,
                "previous_status": previous.value if previous else None,
                "refund_review_required": order.refund_review_required,
                **(
                    {
                        "assignment_id": str(assignment.id),
                        "assignment_state": assignment.state.value,
                        "rider_id": str(assignment.rider_id),
                    }
                    if assignment is not None
                    else {}
                ),
            },
        )
    )


async def lock_order(session: AsyncSession, order_id: UUID) -> Order:
    order = await session.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None:
        raise PublicError(404, "NOT_FOUND", "Order not found")
    return order


def require_order_owner(actor: Actor, order: Order) -> None:
    if actor.role not in {ActorRole.CUSTOMER, ActorRole.RESTAURANT}:
        raise PublicError(403, "FORBIDDEN", "Access denied")
    owner = order.customer_id if actor.role is ActorRole.CUSTOMER else order.restaurant_id
    require_owner(actor, owner, conceal=True)


async def lock_owned_assignment(
    session: AsyncSession,
    order_id: UUID,
    rider_id: UUID,
) -> DeliveryAssignment:
    # The order is already locked. Pickup and delivery leave the job and offer untouched.
    assignment_id = await session.scalar(
        select(DeliveryAssignment.id)
        .where(DeliveryAssignment.order_id == order_id, DeliveryAssignment.rider_id == rider_id)
        .order_by(DeliveryAssignment.accepted_at.desc(), DeliveryAssignment.id)
        .limit(1)
    )
    if assignment_id is None:
        raise PublicError(404, "NOT_FOUND", "Order not found")
    await lock_rider(session, rider_id)
    assignment = await session.get_one(DeliveryAssignment, assignment_id, with_for_update=True)
    if not await rider_account_active(session, rider_id):
        raise authentication_error("INVALID_TOKEN", "Rider account is not active")
    return assignment


async def change_status(
    sessions: async_sessionmaker[AsyncSession], actor: Actor, order_id: UUID, change: StatusChange
) -> OrderState:
    if actor.role is ActorRole.ADMIN:
        raise PublicError(403, "FORBIDDEN", "Access denied")

    async with sessions.begin() as session:
        order = await lock_order(session, order_id)
        assignment = None
        if actor.role is ActorRole.RIDER:
            assignment = await lock_owned_assignment(session, order.id, actor.id)
        else:
            require_order_owner(actor, order)

        previous = order.status
        validate_transition(
            previous,
            change.status,
            actor.role,
            order.payment_status,
            change.reason,
            assigned_rider=assignment is not None,
        )

        now = await db_time(session) if assignment is not None else datetime.now(UTC)
        if assignment is not None:
            transition_assignment(assignment, change.status, now)
        order.status = change.status
        order.updated_at = now
        order.version += 1
        match order.status:
            case OrderStatus.ACCEPTED:
                order.accepted_at = now
            case OrderStatus.READY:
                order.ready_at = now
                session.add(DispatchJob(order_id=order.id, run_after=now))
            case OrderStatus.PICKED_UP:
                order.picked_up_at = now
            case OrderStatus.DELIVERED:
                order.delivered_at = now
            case OrderStatus.CANCELLED:
                order.cancelled_at = now
                order.cancellation_reason = change.reason
                order.refund_review_required = order.payment_status is PaymentStatus.SUCCEEDED

        record_status(session, order, previous, actor.id, now, assignment=assignment)
        result = OrderState.model_validate(order)
    return result


def transition_assignment(
    assignment: DeliveryAssignment,
    target: OrderStatus,
    now: datetime,
) -> None:
    if target is OrderStatus.PICKED_UP and assignment.state is AssignmentState.ACTIVE:
        assignment.state = AssignmentState.PICKED_UP
        assignment.picked_up_at = now
    elif target is OrderStatus.DELIVERED and assignment.state is AssignmentState.PICKED_UP:
        assignment.state = AssignmentState.DELIVERED
        assignment.delivered_at = now
    else:
        raise PublicError(
            409, "INVALID_ASSIGNMENT_TRANSITION", "Assignment does not allow this transition"
        )


async def get_order(
    sessions: async_sessionmaker[AsyncSession], actor: Actor, order_id: UUID
) -> OrderView:
    is_rider = actor.role is ActorRole.RIDER
    latest = select(DeliveryAssignment.id).where(DeliveryAssignment.order_id == Order.id)
    if is_rider:
        latest = latest.where(DeliveryAssignment.rider_id == actor.id)
    latest_id = latest.order_by(DeliveryAssignment.accepted_at.desc(), DeliveryAssignment.id).limit(
        1
    )
    pickup = cast(RestaurantProfile.pickup_location, Geometry("POINT", srid=4326))
    dropoff = cast(Order.delivery_location, Geometry("POINT", srid=4326))
    async with sessions() as session:
        row = (
            await session.execute(
                select(
                    Order,
                    DeliveryAssignment,
                    func.ST_Y(pickup),
                    func.ST_X(pickup),
                    func.ST_Y(dropoff),
                    func.ST_X(dropoff),
                )
                .select_from(Order)
                .join(RestaurantProfile, RestaurantProfile.actor_id == Order.restaurant_id)
                .outerjoin(
                    DeliveryAssignment,
                    DeliveryAssignment.id == latest_id.correlate(Order).scalar_subquery(),
                )
                .where(Order.id == order_id)
            )
        ).one_or_none()
        if row is None:
            raise PublicError(404, "NOT_FOUND", "Order not found")
        order, assignment, pickup_lat, pickup_lng, dropoff_lat, dropoff_lng = row._tuple()
        if is_rider:
            if assignment is None:
                raise PublicError(404, "NOT_FOUND", "Order not found")
            visible = assignment.state is not AssignmentState.DELIVERED
        else:
            visible = actor.role is not ActorRole.ADMIN
            if visible:
                require_order_owner(actor, order)

        items = await session.scalars(
            select(OrderItem).where(OrderItem.order_id == order_id).order_by(OrderItem.position)
        )
        return OrderView(
            **OrderState.model_validate(order).model_dump(),
            assignment=AssignmentView.model_validate(assignment)
            if assignment is not None
            else None,
            pickup_location=Coordinates(lat=pickup_lat, lng=pickup_lng)
            if visible and is_rider
            else None,
            delivery_location=Coordinates(lat=dropoff_lat, lng=dropoff_lng) if visible else None,
            items=[ItemView.model_validate(item) for item in items],
        )
