from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from geoalchemy2 import Geography, WKTElement
from geoalchemy2.elements import WKBElement
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
    true,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class ActorRole(StrEnum):
    CUSTOMER = "customer"
    RESTAURANT = "restaurant"
    RIDER = "rider"
    ADMIN = "admin"


class Actor(Base):
    __tablename__ = "actors"
    __table_args__ = (
        UniqueConstraint("email", name="uq_actors_email"),
        CheckConstraint(
            "email IS NULL OR (email = lower(btrim(email)) "
            "AND email ~ '^[^[:space:]@]+@[^[:space:]@]+[.][^[:space:]@]+$')",
            name="ck_actors_normalized_email",
        ),
        CheckConstraint(
            "(is_evaluation AND role <> 'admin' AND email IS NULL AND password_hash IS NULL) "
            "OR (NOT is_evaluation AND email IS NOT NULL AND password_hash IS NOT NULL "
            "AND password_hash LIKE '$argon2id$%')",
            name="ck_actors_credentials",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    role: Mapped[ActorRole] = mapped_column(
        Enum(
            ActorRole,
            values_callable=lambda roles: [role.value for role in roles],
            name="ck_actors_role",
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
        )
    )
    email: Mapped[str | None] = mapped_column(String(254))
    password_hash: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(server_default=true())
    is_evaluation: Mapped[bool] = mapped_column(server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RiderProfile(Base):
    __tablename__ = "rider_profiles"
    __table_args__ = (CheckConstraint("capacity > 0", name="ck_rider_profiles_capacity"),)

    actor_id: Mapped[UUID] = mapped_column(
        ForeignKey("actors.id", ondelete="CASCADE"), primary_key=True
    )
    capacity: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RestaurantProfile(Base):
    __tablename__ = "restaurant_profiles"
    __table_args__ = (
        Index("ix_restaurant_profiles_pickup_gist", "pickup_location", postgresql_using="gist"),
    )

    actor_id: Mapped[UUID] = mapped_column(
        ForeignKey("actors.id", ondelete="CASCADE"), primary_key=True
    )
    name: Mapped[str] = mapped_column(String(120))
    pickup_location: Mapped[WKBElement] = mapped_column(
        Geography(geometry_type="POINT", srid=4326, spatial_index=False)
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


def pickup_point(*, lat: float, lng: float) -> WKTElement:
    return WKTElement(f"POINT({lng} {lat})", srid=4326)
