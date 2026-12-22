from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.actors.models import Base


class OfferStatus(StrEnum):
    PENDING = "PENDING"
    ACCEPTED = "ACCEPTED"
    EXPIRED = "EXPIRED"
    REVOKED = "REVOKED"


class AssignmentState(StrEnum):
    ACTIVE = "ACTIVE"
    PICKED_UP = "PICKED_UP"
    DELIVERED = "DELIVERED"


class RiderOffer(Base):
    __tablename__ = "rider_offers"
    __table_args__ = (
        UniqueConstraint("id", "order_id", "rider_id", name="uq_rider_offers_identity"),
        CheckConstraint(
            "expires_at = created_at + interval '30 seconds'", name="ck_rider_offers_duration"
        ),
        CheckConstraint(
            "(status = 'PENDING') = (resolved_at IS NULL) AND "
            "(status = 'ACCEPTED') = (accepted_at IS NOT NULL) AND "
            "(accepted_at IS NULL OR (accepted_at >= created_at AND accepted_at < expires_at))",
            name="ck_rider_offers_resolution",
        ),
        Index(
            "uq_rider_offers_pending_order",
            "order_id",
            unique=True,
            postgresql_where=text("status = 'PENDING'"),
        ),
        Index(
            "ix_rider_offers_pending_rider",
            "rider_id",
            "expires_at",
            postgresql_where=text("status = 'PENDING'"),
        ),
        Index("ix_rider_offers_history", "order_id", "rider_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    order_id: Mapped[UUID] = mapped_column(ForeignKey("orders.id", ondelete="RESTRICT"))
    rider_id: Mapped[UUID] = mapped_column(
        ForeignKey("rider_profiles.actor_id", ondelete="RESTRICT")
    )
    status: Mapped[OfferStatus] = mapped_column(
        Enum(OfferStatus, name="ck_rider_offers_status", native_enum=False, create_constraint=True)
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolution_reason: Mapped[str | None] = mapped_column(String(64))


class DeliveryAssignment(Base):
    __tablename__ = "delivery_assignments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["accepted_offer_id", "order_id", "rider_id"],
            ["rider_offers.id", "rider_offers.order_id", "rider_offers.rider_id"],
            name="fk_delivery_assignments_offer_identity",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("accepted_offer_id", name="uq_delivery_assignments_offer"),
        Index("ix_delivery_assignments_order_rider", "order_id", "rider_id"),
        Index(
            "uq_delivery_assignments_active_order",
            "order_id",
            unique=True,
            postgresql_where=text("state IN ('ACTIVE', 'PICKED_UP')"),
        ),
        Index(
            "ix_delivery_assignments_active_rider",
            "rider_id",
            postgresql_where=text("state IN ('ACTIVE', 'PICKED_UP')"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    order_id: Mapped[UUID] = mapped_column(ForeignKey("orders.id", ondelete="RESTRICT"))
    rider_id: Mapped[UUID] = mapped_column(
        ForeignKey("rider_profiles.actor_id", ondelete="RESTRICT")
    )
    accepted_offer_id: Mapped[UUID]
    state: Mapped[AssignmentState] = mapped_column(
        Enum(
            AssignmentState,
            name="ck_delivery_assignments_state",
            native_enum=False,
            create_constraint=True,
        )
    )
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    picked_up_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
