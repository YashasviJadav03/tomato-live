from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from geoalchemy2 import Geography
from geoalchemy2.elements import WKBElement
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.actors.models import Base
from app.orders.policy import MAX_AMOUNT, MAX_QUANTITY, OrderStatus, PaymentStatus


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint(f"total BETWEEN 1 AND {MAX_AMOUNT}", name="ck_orders_total"),
        CheckConstraint("currency = 'INR'", name="ck_orders_currency"),
        CheckConstraint("version > 0", name="ck_orders_version"),
        CheckConstraint(
            "status IN ('PLACED', 'CANCELLED') OR payment_status = 'SUCCEEDED'",
            name="ck_orders_fulfillment_requires_payment",
        ),
        CheckConstraint(
            "refund_review_required = (status = 'CANCELLED' AND payment_status = 'SUCCEEDED')",
            name="ck_orders_refund_review",
        ),
        Index("ix_orders_customer", "customer_id"),
        Index("ix_orders_restaurant", "restaurant_id"),
        Index(
            "ix_orders_ready_pressure",
            "restaurant_id",
            postgresql_where=text("status = 'READY' AND payment_status = 'SUCCEEDED'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    customer_id: Mapped[UUID] = mapped_column(ForeignKey("actors.id", ondelete="RESTRICT"))
    restaurant_id: Mapped[UUID] = mapped_column(
        ForeignKey("restaurant_profiles.actor_id", ondelete="RESTRICT")
    )
    status: Mapped[OrderStatus] = mapped_column(
        Enum(OrderStatus, name="ck_orders_status", native_enum=False, create_constraint=True)
    )
    payment_status: Mapped[PaymentStatus] = mapped_column(
        Enum(
            PaymentStatus,
            name="ck_orders_payment_status",
            native_enum=False,
            create_constraint=True,
        )
    )
    total: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    delivery_location: Mapped[WKBElement] = mapped_column(
        Geography("POINT", srid=4326, spatial_index=False)
    )
    version: Mapped[int]
    refund_review_required: Mapped[bool] = mapped_column(server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    picked_up_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancellation_reason: Mapped[str | None] = mapped_column(String(240))


class OrderItem(Base):
    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint(f"quantity BETWEEN 1 AND {MAX_QUANTITY}", name="ck_order_items_quantity"),
        CheckConstraint(f"unit_price BETWEEN 1 AND {MAX_AMOUNT}", name="ck_order_items_unit_price"),
        CheckConstraint("position >= 0", name="ck_order_items_position"),
    )

    order_id: Mapped[UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="RESTRICT"), primary_key=True
    )
    position: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    quantity: Mapped[int]
    unit_price: Mapped[int] = mapped_column(BigInteger)


class OrderStatusHistory(Base):
    __tablename__ = "order_status_history"
    __table_args__ = (CheckConstraint("version > 0", name="ck_order_status_history_version"),)

    order_id: Mapped[UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="RESTRICT"), primary_key=True
    )
    version: Mapped[int] = mapped_column(primary_key=True)
    previous_status: Mapped[OrderStatus | None] = mapped_column(
        Enum(
            OrderStatus,
            name="ck_history_previous_status",
            native_enum=False,
            create_constraint=True,
        )
    )
    new_status: Mapped[OrderStatus] = mapped_column(
        Enum(OrderStatus, name="ck_history_new_status", native_enum=False, create_constraint=True)
    )
    actor_id: Mapped[UUID | None] = mapped_column(ForeignKey("actors.id", ondelete="RESTRICT"))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str | None] = mapped_column(String(240))


class OrderIdempotency(Base):
    __tablename__ = "order_idempotency"
    __table_args__ = (UniqueConstraint("order_id", name="uq_order_idempotency_order"),)

    customer_id: Mapped[UUID] = mapped_column(
        ForeignKey("actors.id", ondelete="RESTRICT"), primary_key=True
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    response_status: Mapped[int]
    response_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    order_id: Mapped[UUID] = mapped_column(
        ForeignKey("orders.id", deferrable=True, initially="DEFERRED")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DispatchJob(Base):
    __tablename__ = "dispatch_jobs"
    __table_args__ = (
        UniqueConstraint("order_id", name="uq_dispatch_jobs_order"),
        CheckConstraint(
            "state IN ('PENDING', 'LEASED', 'DONE', 'FAILED')", name="ck_dispatch_jobs_state"
        ),
        CheckConstraint("attempts >= 0", name="ck_dispatch_jobs_attempts"),
        CheckConstraint(
            "(state = 'LEASED' AND lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL) OR "
            "(state <> 'LEASED' AND lease_owner IS NULL AND lease_expires_at IS NULL)",
            name="ck_dispatch_jobs_lease",
        ),
        Index(
            "ix_dispatch_jobs_due", "run_after", "id", postgresql_where=text("state = 'PENDING'")
        ),
        Index(
            "ix_dispatch_jobs_expired_lease",
            "lease_expires_at",
            postgresql_where=text("state = 'LEASED'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    order_id: Mapped[UUID] = mapped_column(ForeignKey("orders.id", ondelete="RESTRICT"))
    state: Mapped[str] = mapped_column(String(10), server_default="PENDING")
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(server_default="0")
    lease_owner: Mapped[str | None] = mapped_column(String(128))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_failure_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class OrderEvent(Base):
    __tablename__ = "order_events"
    __table_args__ = (
        UniqueConstraint("order_id", "version", name="uq_order_events_version"),
        CheckConstraint("version > 0", name="ck_order_events_version"),
        Index(
            "ix_order_events_unpublished",
            "occurred_at",
            "id",
            postgresql_where=text("published_at IS NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    order_id: Mapped[UUID] = mapped_column(ForeignKey("orders.id", ondelete="RESTRICT"))
    version: Mapped[int]
    event_type: Mapped[str] = mapped_column(String(50))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
