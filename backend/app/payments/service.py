from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.errors import PublicError
from app.orders.models import OrderEvent
from app.orders.policy import OrderStatus, PaymentStatus
from app.orders.schemas import MinorAmount
from app.orders.service import lock_order
from app.payments.models import PaymentEvent


class PaymentData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: UUID
    amount: MinorAmount


class PaymentWebhook(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Annotated[
        str,
        Field(strict=True, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$"),
    ]
    type: Literal["payment.succeeded"]
    data: PaymentData


class PaymentResult(BaseModel):
    order_id: UUID
    payment_status: PaymentStatus
    refund_review_required: bool


def replayed() -> PublicError:
    return PublicError(409, "PAYMENT_EVENT_REPLAYED", "Payment event was already processed")


async def apply_payment(
    sessions: async_sessionmaker[AsyncSession], webhook: PaymentWebhook, body_digest: str
) -> PaymentResult:
    async with sessions.begin() as session:
        order = await lock_order(session, webhook.data.order_id)
        if await session.get(PaymentEvent, webhook.id) is not None:
            raise replayed()
        if order.payment_status is PaymentStatus.SUCCEEDED:
            raise PublicError(409, "ORDER_ALREADY_PAID", "Order already has a successful payment")
        if order.total != webhook.data.amount:
            raise PublicError(
                409, "PAYMENT_AMOUNT_MISMATCH", "Payment amount differs from order total"
            )

        # A reused event ID can race on different order locks. The global key settles that race.
        inserted = await session.scalar(
            insert(PaymentEvent)
            .values(
                provider_event_id=webhook.id,
                order_id=order.id,
                event_type=webhook.type,
                amount=webhook.data.amount,
                body_digest=body_digest,
            )
            .on_conflict_do_nothing(index_elements=["provider_event_id"])
            .returning(PaymentEvent.provider_event_id)
        )
        if inserted is None:
            raise replayed()

        now = datetime.now(UTC)
        order.payment_status = PaymentStatus.SUCCEEDED
        order.refund_review_required = order.status is OrderStatus.CANCELLED
        order.version += 1
        order.updated_at = now
        session.add(
            OrderEvent(
                order_id=order.id,
                version=order.version,
                event_type="payment.succeeded",
                occurred_at=now,
                payload={
                    "amount": order.total,
                    "currency": order.currency,
                    "refund_review_required": order.refund_review_required,
                },
            )
        )
        result = PaymentResult(
            order_id=order.id,
            payment_status=order.payment_status,
            refund_review_required=order.refund_review_required,
        )
    return result
