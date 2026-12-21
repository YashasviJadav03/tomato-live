from datetime import UTC, datetime
from http import HTTPStatus
from uuid import UUID, uuid4

from geoalchemy2 import Geometry
from sqlalchemy import cast, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.actors.models import Actor, ActorRole, RestaurantProfile
from app.auth.dependencies import require_owner
from app.core.errors import PublicError
from app.core.geography import Coordinates, geography_point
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


async def change_status(
    sessions: async_sessionmaker[AsyncSession], actor: Actor, order_id: UUID, change: StatusChange
) -> OrderState:
    # Rider authorization requires an authoritative assignment, which a later phase will provide.
    if actor.role not in {ActorRole.CUSTOMER, ActorRole.RESTAURANT}:
        raise PublicError(403, "FORBIDDEN", "Access denied")

    async with sessions.begin() as session:
        order = await lock_order(session, order_id)
        require_order_owner(actor, order)
        previous = order.status
        validate_transition(
            previous, change.status, actor.role, order.payment_status, change.reason
        )

        now = datetime.now(UTC)
        order.status = change.status
        order.updated_at = now
        order.version += 1
        match order.status:
            case OrderStatus.ACCEPTED:
                order.accepted_at = now
            case OrderStatus.READY:
                order.ready_at = now
                session.add(DispatchJob(order_id=order.id, run_after=now))
            case OrderStatus.CANCELLED:
                order.cancelled_at = now
                order.cancellation_reason = change.reason
                order.refund_review_required = order.payment_status is PaymentStatus.SUCCEEDED

        record_status(session, order, previous, actor.id, now)
        result = OrderState.model_validate(order)
    return result


async def get_order(
    sessions: async_sessionmaker[AsyncSession], actor: Actor, order_id: UUID
) -> OrderView:
    if actor.role is ActorRole.RIDER:
        raise PublicError(403, "FORBIDDEN", "Access denied")
    async with sessions() as session:
        order = await session.get(Order, order_id)
        if order is None:
            raise PublicError(404, "NOT_FOUND", "Order not found")
        delivery = None
        if actor.role is not ActorRole.ADMIN:
            require_order_owner(actor, order)
            point = cast(Order.delivery_location, Geometry("POINT", srid=4326))
            lat, lng = (
                await session.execute(
                    select(func.ST_Y(point), func.ST_X(point)).where(Order.id == order_id)
                )
            ).one()
            delivery = Coordinates(lat=lat, lng=lng)
        items = await session.scalars(
            select(OrderItem).where(OrderItem.order_id == order_id).order_by(OrderItem.position)
        )
        return OrderView(
            **OrderState.model_validate(order).model_dump(),
            delivery_location=delivery,
            items=[ItemView.model_validate(item) for item in items],
        )
