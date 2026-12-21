from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from uuid import UUID

from geoalchemy2.elements import WKBElement, WKTElement
from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.actors.models import Actor, ActorRole, RiderProfile
from app.locations.models import RiderLocation
from app.locations.service import fresh_at


@dataclass(frozen=True, slots=True)
class NearbyRider:
    rider_id: UUID
    distance_meters: float
    last_seen_at: datetime
    capacity: int


def nearby_rider_query(
    pickup_location: WKTElement | WKBElement,
    radius_meters: float,
    limit: int,
    excluded_rider_ids: Collection[UUID] = (),
    *,
    reference_time: ColumnElement[datetime] | None = None,
    eligibility: Collection[ColumnElement[bool]] = (),
) -> Select[tuple[UUID, float, datetime, int]]:
    if (
        isinstance(radius_meters, bool)
        or not isfinite(radius_meters)
        or not 0 < radius_meters <= 100_000
    ):
        raise ValueError("Radius must be in (0, 100000] meters")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Candidate limit must be between 1 and 100")
    if pickup_location.srid != 4326:
        raise ValueError("Pickup geography must use SRID 4326")

    if isinstance(pickup_location, WKTElement):
        pickup = func.ST_GeogFromText(pickup_location.as_ewkt().data)
    else:
        pickup = func.ST_GeogFromWKB(bytes.fromhex(pickup_location.desc))
    distance = func.ST_Distance(RiderLocation.position, pickup, True).label("distance_meters")
    reference = func.statement_timestamp() if reference_time is None else reference_time
    query = (
        select(RiderLocation.rider_id, distance, RiderLocation.last_seen_at)
        .join(Actor, Actor.id == RiderLocation.rider_id)
        .where(
            Actor.is_active,
            Actor.role == ActorRole.RIDER,
            fresh_at(reference),
            func.ST_DWithin(RiderLocation.position, pickup, radius_meters, True),
            *eligibility,
        )
        .order_by(distance, RiderLocation.rider_id)
        .limit(limit)
    )
    if excluded_rider_ids:
        query = query.where(RiderLocation.rider_id.not_in(excluded_rider_ids))
    # The location FK guarantees a profile. Read capacity for the bounded result only.
    nearest = query.subquery()
    return (
        select(
            nearest.c.rider_id,
            nearest.c.distance_meters,
            nearest.c.last_seen_at,
            RiderProfile.capacity,
        )
        .join(RiderProfile, RiderProfile.actor_id == nearest.c.rider_id)
        .order_by(nearest.c.distance_meters, nearest.c.rider_id)
    )


async def find_nearby_riders(
    session: AsyncSession,
    pickup_location: WKTElement | WKBElement,
    radius_meters: float,
    limit: int,
    excluded_rider_ids: Collection[UUID] = (),
) -> list[NearbyRider]:
    query = nearby_rider_query(pickup_location, radius_meters, limit, excluded_rider_ids)
    return [NearbyRider(*row) for row in (await session.execute(query)).tuples()]
