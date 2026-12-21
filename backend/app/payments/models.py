from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.actors.models import Base
from app.orders.models import Order
from app.orders.policy import MAX_AMOUNT


class PaymentEvent(Base):
    __tablename__ = "payment_events"
    __table_args__ = (
        UniqueConstraint("order_id", name="uq_payment_events_order"),
        CheckConstraint(f"amount BETWEEN 1 AND {MAX_AMOUNT}", name="ck_payment_events_amount"),
        CheckConstraint("event_type = 'payment.succeeded'", name="ck_payment_events_type"),
    )

    provider_event_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    order_id: Mapped[UUID] = mapped_column(ForeignKey(Order.id, ondelete="RESTRICT"))
    event_type: Mapped[str] = mapped_column(String(32))
    amount: Mapped[int] = mapped_column(BigInteger)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    body_digest: Mapped[str] = mapped_column(String(64))
