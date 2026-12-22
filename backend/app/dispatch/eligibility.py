from collections.abc import Collection
from datetime import datetime, timedelta
from uuid import UUID

from geoalchemy2.elements import WKBElement
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.actors.models import Actor, ActorRole, RiderProfile
from app.dispatch.models import AssignmentState, DeliveryAssignment, OfferStatus, RiderOffer
from app.locations.candidates import NearbyRider, nearby_rider_query
from app.locations.models import RiderLocation

OFFER_LIFETIME = timedelta(seconds=30)
ACTIVE_ASSIGNMENTS = (AssignmentState.ACTIVE, AssignmentState.PICKED_UP)


def offer_is_live(offer: RiderOffer, now: datetime) -> bool:
    return offer.status is OfferStatus.PENDING and now < offer.expires_at


def valid_pending_offer(now: ColumnElement[datetime] | datetime) -> ColumnElement[bool]:
    return (RiderOffer.status == OfferStatus.PENDING) & (RiderOffer.expires_at > now)


def occupied_slots(
    rider_id: ColumnElement[UUID],
    now: ColumnElement[datetime],
    *,
    exclude_offer_id: UUID | None = None,
) -> ColumnElement[int]:
    assignments = (
        select(func.count())
        .select_from(DeliveryAssignment)
        .where(
            DeliveryAssignment.rider_id == rider_id,
            DeliveryAssignment.state.in_(ACTIVE_ASSIGNMENTS),
        )
        .correlate_except(DeliveryAssignment)
    )
    offers = (
        select(func.count())
        .select_from(RiderOffer)
        .where(
            RiderOffer.rider_id == rider_id,
            valid_pending_offer(now),
        )
        .correlate_except(RiderOffer)
    )
    if exclude_offer_id is not None:
        offers = offers.where(RiderOffer.id != exclude_offer_id)
    return assignments.scalar_subquery() + offers.scalar_subquery()


def has_capacity(exclude_offer_id: UUID | None = None) -> ColumnElement[bool]:
    # The profile and both counts must correlate to the individual candidate before LIMIT.
    return (
        select(RiderProfile.actor_id)
        .where(
            RiderProfile.actor_id == RiderLocation.rider_id,
            occupied_slots(
                RiderProfile.actor_id.expression,
                func.statement_timestamp(),
                exclude_offer_id=exclude_offer_id,
            )
            < RiderProfile.capacity,
        )
        .correlate(RiderLocation)
        .exists()
    )


async def acceptance_location(
    session: AsyncSession, rider_id: UUID, offer_id: UUID
) -> datetime | None:
    """Read eligibility and the latest ping after the rider profile lock is held."""
    locations = await session.scalars(
        select(RiderLocation.last_seen_at)
        .join(RiderProfile, RiderProfile.actor_id == RiderLocation.rider_id)
        .join(Actor, Actor.id == RiderProfile.actor_id)
        .where(
            RiderProfile.actor_id == rider_id,
            Actor.role == ActorRole.RIDER,
            Actor.is_active,
            occupied_slots(
                RiderProfile.actor_id.expression,
                func.statement_timestamp(),
                exclude_offer_id=offer_id,
            )
            < RiderProfile.capacity,
        )
        .with_for_update(read=True, of=Actor)
    )
    return locations.one_or_none()


async def lock_rider(session: AsyncSession, rider_id: UUID) -> None:
    # NO KEY UPDATE conflicts with other reservations but permits FK key-share locks from pings.
    await session.execute(
        select(RiderProfile.actor_id)
        .where(RiderProfile.actor_id == rider_id)
        .with_for_update(key_share=True)
    )


async def rider_account_active(session: AsyncSession, rider_id: UUID) -> bool:
    actor_id = await session.scalar(
        select(Actor.id)
        .where(Actor.id == rider_id, Actor.role == ActorRole.RIDER, Actor.is_active)
        .with_for_update(read=True)
    )
    return actor_id is not None


async def find_eligible_rider(
    session: AsyncSession,
    pickup: WKBElement,
    radius_meters: float,
    *,
    excluded: Collection[UUID] = (),
    rider_id: UUID | None = None,
    order_id: UUID | None = None,
    retry_cutoff: datetime | None = None,
    exclude_offer_id: UUID | None = None,
) -> NearbyRider | None:
    predicates = [has_capacity(exclude_offer_id)]
    if rider_id is not None:
        predicates.append(RiderLocation.rider_id == rider_id)
    if order_id is not None:
        tried = (
            select(RiderOffer.id)
            .where(
                RiderOffer.order_id == order_id,
                RiderOffer.rider_id == RiderLocation.rider_id,
            )
            .correlate(RiderLocation)
        )
        if retry_cutoff is not None:
            tried = tried.where(RiderOffer.resolved_at > retry_cutoff)
        predicates.append(~tried.exists())
    query = nearby_rider_query(pickup, radius_meters, 1, excluded, eligibility=predicates)
    row = (await session.execute(query)).tuples().one_or_none()
    return NearbyRider(*row) if row is not None else None
