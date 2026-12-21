from datetime import datetime
from uuid import UUID

from geoalchemy2 import Geography
from geoalchemy2.elements import WKBElement
from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index
from sqlalchemy.orm import Mapped, mapped_column

from app.actors.models import Base


class RiderLocation(Base):
    __tablename__ = "rider_locations"
    __table_args__ = (
        CheckConstraint("revision > 0", name="ck_rider_locations_revision"),
        Index("ix_rider_locations_position", "position", postgresql_using="gist"),
    )

    rider_id: Mapped[UUID] = mapped_column(
        ForeignKey("rider_profiles.actor_id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[WKBElement] = mapped_column(Geography("POINT", srid=4326, spatial_index=False))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    device_recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revision: Mapped[int] = mapped_column(BigInteger)
