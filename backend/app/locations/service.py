from datetime import UTC, datetime, timedelta
from uuid import UUID

from geoalchemy2 import Geography
from sqlalchemy import DateTime, Select, and_, func, literal, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.elements import ColumnElement

from app.actors.models import RiderProfile
from app.core.errors import PublicError
from app.core.geography import geography_point
from app.locations.models import RiderLocation
from app.locations.schemas import LocationPing, LocationResult

FRESH_FOR = timedelta(seconds=60)
MAX_DEVICE_AGE = timedelta(seconds=60)
MAX_DEVICE_LEAD = timedelta(seconds=5)


def fresh_at(reference: ColumnElement[datetime]) -> ColumnElement[bool]:
    return RiderLocation.last_seen_at > reference - literal(FRESH_FOR)


def device_window(recorded_at: ColumnElement[datetime]) -> ColumnElement[bool]:
    now = func.statement_timestamp()
    return recorded_at.between(now - literal(MAX_DEVICE_AGE), now + literal(MAX_DEVICE_LEAD))


async def ingest_location(
    sessions: async_sessionmaker[AsyncSession], rider_id: UUID, ping: LocationPing
) -> LocationResult:
    async with sessions.begin() as session:
        observed = literal(ping.recorded_at, type_=DateTime(timezone=True))
        position = literal(
            geography_point(lat=ping.lat, lng=ping.lng),
            type_=Geography("POINT", srid=4326, spatial_index=False),
        )
        source: Select[tuple[UUID, object, datetime, datetime, int]] = select(
            RiderProfile.actor_id, position, func.clock_timestamp(), observed, literal(1)
        ).where(RiderProfile.actor_id == rider_id)
        if ping.recorded_at is not None:
            source = source.where(device_window(observed))

        insert_location = insert(RiderLocation).from_select(
            ["rider_id", "position", "last_seen_at", "device_recorded_at", "revision"], source
        )
        current, proposed = RiderLocation, insert_location.excluded
        statement = insert_location.on_conflict_do_update(
            index_elements=[current.rider_id],
            set_={
                "position": proposed.position,
                "last_seen_at": func.greatest(current.last_seen_at, func.clock_timestamp()),
                "device_recorded_at": func.coalesce(
                    proposed.device_recorded_at, current.device_recorded_at
                ),
                "revision": current.revision + 1,
            },
            where=or_(
                proposed.device_recorded_at.is_(None),
                and_(
                    device_window(proposed.device_recorded_at),
                    or_(
                        current.device_recorded_at.is_(None),
                        proposed.device_recorded_at > current.device_recorded_at,
                    ),
                ),
            ),
        ).returning(current.last_seen_at, current.revision)
        accepted = (await session.execute(statement)).one_or_none()
        if accepted is not None:
            return LocationResult(
                rider_id=rider_id,
                accepted=True,
                last_seen_at=accepted.last_seen_at.astimezone(UTC),
                revision=accepted.revision,
            )
        return await ignored_location(session, rider_id, ping.recorded_at)


async def ignored_location(
    session: AsyncSession, rider_id: UUID, recorded_at: datetime | None
) -> LocationResult:
    current = (
        await session.execute(
            select(RiderLocation.last_seen_at, RiderLocation.revision).where(
                RiderLocation.rider_id == rider_id
            )
        )
    ).one_or_none()
    if recorded_at is not None:
        valid = await session.scalar(
            select(device_window(literal(recorded_at, type_=DateTime(timezone=True))))
        )
        if not valid:
            raise PublicError(
                422, "VALIDATION_ERROR", "Device timestamp is outside the allowed window"
            )
    if current is None:
        raise PublicError(403, "FORBIDDEN", "An active rider profile is required")
    return LocationResult(
        rider_id=rider_id,
        accepted=False,
        last_seen_at=current.last_seen_at.astimezone(UTC),
        revision=current.revision,
    )
