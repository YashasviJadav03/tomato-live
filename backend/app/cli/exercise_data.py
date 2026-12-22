"""Remove only the actors and orders provisioned by a local exercise."""

from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.actors.models import Actor
from app.dispatch.models import DeliveryAssignment, RiderOffer
from app.orders.models import (
    DispatchJob,
    Order,
    OrderEvent,
    OrderIdempotency,
    OrderItem,
    OrderStatusHistory,
)
from app.payments.models import PaymentEvent


async def remove_exercise_data(
    sessions: async_sessionmaker[AsyncSession], actors: set[UUID]
) -> None:
    if not actors:
        return
    async with sessions.begin() as session:
        owned = list(
            await session.scalars(
                select(Order.id)
                .where(Order.customer_id.in_(actors))
                .order_by(Order.id)
                .with_for_update()
            )
        )
        for model in (
            DeliveryAssignment,
            RiderOffer,
            OrderEvent,
            OrderStatusHistory,
            OrderIdempotency,
            OrderItem,
            PaymentEvent,
            DispatchJob,
        ):
            await session.execute(delete(model).where(model.order_id.in_(owned)))
        await session.execute(delete(Order).where(Order.id.in_(owned)))
        await session.execute(delete(Actor).where(Actor.id.in_(actors)))
