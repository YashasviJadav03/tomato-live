from dataclasses import dataclass
from datetime import datetime, timedelta
from random import uniform
from time import perf_counter
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.actors.models import RestaurantProfile
from app.core.config import Settings
from app.dispatch.eligibility import OFFER_LIFETIME, find_eligible_rider, lock_rider, offer_is_live
from app.dispatch.models import DeliveryAssignment, OfferStatus, RiderOffer
from app.dispatch.queue import Claim, LeaseLost, check_lease, finish_claim, lock_job
from app.orders.models import Order, OrderEvent
from app.orders.policy import OrderStatus, PaymentStatus
from app.orders.service import lock_order

MAX_CONTENTION_TRIES = 8


@dataclass(frozen=True, slots=True)
class Result:
    outcome: str
    rider_id: UUID | None = None
    search_ms: float = 0
    first_offer_ms: float | None = None
    contentions: int = 0


def record_decision(
    session: AsyncSession,
    order: Order,
    offer: RiderOffer,
    event_type: str,
    now: datetime,
    *,
    attempt: int,
    radius: float | None = None,
    distance: float | None = None,
    replacement: bool = False,
    assignment_id: UUID | None = None,
) -> None:
    order.version += 1
    session.add(
        OrderEvent(
            order_id=order.id,
            version=order.version,
            occurred_at=now,
            event_type=event_type,
            payload={
                "rider_id": str(offer.rider_id),
                "offer_id": str(offer.id),
                "attempt": attempt,
                "radius_meters": radius,
                "distance_meters": distance,
                "reason": offer.resolution_reason,
                "replacement": replacement,
                **(
                    {"assignment_id": str(assignment_id), "assignment_state": "ACTIVE"}
                    if assignment_id is not None
                    else {}
                ),
            },
        )
    )


def retry_at(now: datetime, settings: Settings, attempts: int = 1) -> datetime:
    delay = settings.dispatch_retry_seconds * 2 ** min(2, max(0, attempts - 1))
    return now + timedelta(seconds=delay + uniform(0, delay / 4))


async def process_claim(
    sessions: async_sessionmaker[AsyncSession],
    claim: Claim,
    settings: Settings,
) -> Result:
    excluded: set[UUID] = set()
    search_ms = 0.0
    try:
        for _ in range(MAX_CONTENTION_TRIES):
            result = await try_dispatch(sessions, claim, settings, excluded)
            search_ms += result.search_ms
            if result.outcome != "capacity_contention":
                return Result(
                    result.outcome, result.rider_id, search_ms, result.first_offer_ms, len(excluded)
                )
            if result.rider_id is not None:
                excluded.add(result.rider_id)
        async with sessions.begin() as session:
            await lock_order(session, claim.order_id)
            job = await lock_job(session, claim)
            now = await check_lease(session, job)
            await finish_claim(session, claim, run_after=retry_at(now, settings, job.attempts))
        return Result("contention_retry", search_ms=search_ms, contentions=len(excluded))
    except LeaseLost:
        return Result("lease_lost", search_ms=search_ms, contentions=len(excluded))


async def try_dispatch(
    sessions: async_sessionmaker[AsyncSession],
    claim: Claim,
    settings: Settings,
    excluded: set[UUID],
) -> Result:
    async with sessions.begin() as session:
        # Acceptance acquires the same order and job locks before touching rider capacity.
        order = await lock_order(session, claim.order_id)
        job = await lock_job(session, claim)
        assigned = await session.scalar(
            select(DeliveryAssignment.id).where(DeliveryAssignment.order_id == order.id).limit(1)
        )
        ready = (
            order.status is OrderStatus.READY and order.payment_status is PaymentStatus.SUCCEEDED
        )
        pending = await session.scalar(
            select(RiderOffer).where(
                RiderOffer.order_id == order.id,
                RiderOffer.status == OfferStatus.PENDING,
            )
        )
        if pending is not None:
            now = await check_lease(session, job)
            if ready and assigned is None and offer_is_live(pending, now):
                await finish_claim(session, claim, run_after=pending.expires_at)
                return Result("offer_still_pending")
            await lock_rider(session, pending.rider_id)
            await session.execute(
                select(RiderOffer.id).where(RiderOffer.id == pending.id).with_for_update()
            )
            now = await check_lease(session, job)
            pending.resolved_at = now
            if now >= pending.expires_at:
                pending.status = OfferStatus.EXPIRED
                pending.resolution_reason = "timeout"
                outcome = "offer_expired"
            else:
                pending.status = OfferStatus.REVOKED
                pending.resolution_reason = "order_ineligible"
                outcome = "offer_revoked"
            record_decision(
                session, order, pending, f"dispatch.{outcome}", now, attempt=job.attempts
            )
            await finish_claim(
                session,
                claim,
                state="PENDING" if ready and assigned is None else "DONE",
                run_after=now,
            )
            return Result(outcome)

        if not ready or assigned is not None:
            await finish_claim(session, claim, state="DONE")
            return Result("order_ineligible")

        pickup = await session.scalar(
            select(RestaurantProfile.pickup_location).where(
                RestaurantProfile.actor_id == order.restaurant_id
            )
        )
        if pickup is None:
            raise RuntimeError("Missing order pickup geography")
        now = await check_lease(session, job)
        radius = settings.dispatch_radius_meters
        started = perf_counter()
        candidate = await find_eligible_rider(
            session,
            pickup,
            radius,
            excluded=excluded,
            order_id=order.id,
        )
        if candidate is None:
            candidate = await find_eligible_rider(
                session,
                pickup,
                radius,
                excluded=excluded,
                order_id=order.id,
                retry_cutoff=now - timedelta(seconds=settings.dispatch_offer_cooldown_seconds),
            )
        search_ms = (perf_counter() - started) * 1000
        if candidate is None:
            now = await check_lease(session, job)
            await finish_claim(session, claim, run_after=retry_at(now, settings, job.attempts))
            return Result("no_candidate", search_ms=search_ms)

        await lock_rider(session, candidate.rider_id)
        await check_lease(session, job)
        # A new SQL snapshot is essential after waiting for a competing rider reservation.
        verified = await find_eligible_rider(session, pickup, radius, rider_id=candidate.rider_id)
        if verified is None:
            return Result("capacity_contention", candidate.rider_id, search_ms)

        prior = await session.scalar(
            select(RiderOffer.id).where(RiderOffer.order_id == order.id).limit(1)
        )
        now = await check_lease(session, job)
        offer = RiderOffer(
            id=uuid4(),
            order_id=order.id,
            rider_id=verified.rider_id,
            status=OfferStatus.PENDING,
            created_at=now,
            expires_at=now + OFFER_LIFETIME,
        )
        session.add(offer)
        record_decision(
            session,
            order,
            offer,
            "dispatch.offer_created",
            now,
            attempt=job.attempts,
            radius=radius,
            distance=verified.distance_meters,
            replacement=prior is not None,
        )
        await finish_claim(session, claim, run_after=offer.expires_at)
        first_ms = (
            (now - order.ready_at).total_seconds() * 1000
            if prior is None and order.ready_at
            else None
        )
        return Result("offer_created", verified.rider_id, search_ms, first_ms)


async def retry_failure(
    sessions: async_sessionmaker[AsyncSession],
    claim: Claim,
    failure: str,
) -> None:
    try:
        async with sessions.begin() as session:
            await lock_order(session, claim.order_id)
            job = await lock_job(session, claim)
            now = await check_lease(session, job)
            delay = min(60, 2 ** min(job.attempts, 6))
            await finish_claim(
                session, claim, run_after=now + timedelta(seconds=delay), failure=failure
            )
    except LeaseLost:
        # An expired lease stays recoverable and a newer claim owns its own state.
        return
