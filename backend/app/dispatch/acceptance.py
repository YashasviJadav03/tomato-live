from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.dependencies import authentication_error
from app.core.config import Settings
from app.core.errors import PublicError
from app.dispatch.eligibility import (
    ACTIVE_ASSIGNMENTS,
    acceptance_location,
    lock_rider,
    offer_is_live,
    rider_account_active,
)
from app.dispatch.models import AssignmentState, DeliveryAssignment, OfferStatus, RiderOffer
from app.dispatch.queue import complete_accepted_job, db_time, lock_order_job, requeue_revoked_offer
from app.dispatch.routes import read_route
from app.dispatch.service import record_decision
from app.locations.service import FRESH_FOR
from app.orders.policy import OrderStatus, PaymentStatus
from app.orders.service import lock_order


class AcceptanceResult(BaseModel):
    offer_id: UUID
    order_id: UUID
    assignment_id: UUID
    rider_id: UUID
    status: Literal["ACCEPTED"] = "ACCEPTED"
    order_status: OrderStatus
    accepted_at: datetime


def accepted_result(assignment: DeliveryAssignment, order_status: OrderStatus) -> AcceptanceResult:
    return AcceptanceResult(
        offer_id=assignment.accepted_offer_id,
        order_id=assignment.order_id,
        assignment_id=assignment.id,
        rider_id=assignment.rider_id,
        order_status=order_status,
        accepted_at=assignment.accepted_at,
    )


async def accept_offer(
    sessions: async_sessionmaker[AsyncSession],
    rider_id: UUID,
    offer_id: UUID,
    settings: Settings,
) -> AcceptanceResult:
    async with sessions.begin() as session:
        result = await accept_locked(session, rider_id, offer_id, settings)
    # A revoked reservation is durable even though the HTTP response is a conflict.
    if isinstance(result, PublicError):
        raise result
    return result


async def accept_locked(
    session: AsyncSession,
    rider_id: UUID,
    offer_id: UUID,
    settings: Settings,
) -> AcceptanceResult | PublicError:
    owned_offer = (RiderOffer.id == offer_id, RiderOffer.rider_id == rider_id)
    order_id = await session.scalar(select(RiderOffer.order_id).where(*owned_offer))
    if order_id is None:
        raise PublicError(404, "NOT_FOUND", "Offer not found")

    order = await lock_order(session, order_id)
    job = await lock_order_job(session, order.id)
    await lock_rider(session, rider_id)
    offer = await session.scalar(
        select(RiderOffer).where(*owned_offer, RiderOffer.order_id == order.id).with_for_update()
    )
    if offer is None:
        raise PublicError(404, "NOT_FOUND", "Offer not found")
    if offer.status is OfferStatus.ACCEPTED:
        assignment = (
            await session.scalars(
                select(DeliveryAssignment)
                .where(DeliveryAssignment.accepted_offer_id == offer.id)
                .with_for_update()
            )
        ).one()
        if not await rider_account_active(session, rider_id):
            raise authentication_error("INVALID_TOKEN", "Rider account is not active")
        return accepted_result(assignment, order.status)
    if offer.status is OfferStatus.EXPIRED or (
        offer.status is OfferStatus.PENDING and not offer_is_live(offer, await db_time(session))
    ):
        # The durable worker owns expiration cleanup, including delayed cleanup after timeout.
        raise PublicError(409, "OFFER_EXPIRED", "Offer has expired")
    if offer.status is not OfferStatus.PENDING:
        raise PublicError(409, "OFFER_REVOKED", "Offer is no longer pending")

    if order.status is not OrderStatus.READY or order.payment_status is not PaymentStatus.SUCCEEDED:
        raise PublicError(409, "ORDER_NOT_READY", "Order is not ready for assignment")
    conflicting = await session.scalar(
        select(DeliveryAssignment.id)
        .where(
            DeliveryAssignment.order_id == order.id,
            DeliveryAssignment.state.in_(ACTIVE_ASSIGNMENTS),
        )
        .with_for_update()
    )
    if conflicting is not None:
        raise PublicError(409, "ORDER_ALREADY_ASSIGNED", "Order already has an active assignment")

    last_seen = await acceptance_location(session, rider_id, offer.id)
    now = await db_time(session)
    if not offer_is_live(offer, now):
        raise PublicError(409, "OFFER_EXPIRED", "Offer has expired")
    if last_seen is None or last_seen <= now - FRESH_FOR:
        offer.status = OfferStatus.REVOKED
        offer.resolved_at = now
        offer.resolution_reason = "rider_ineligible"
        record_decision(session, order, offer, "dispatch.offer_revoked", now, attempt=job.attempts)
        requeue_revoked_offer(job, now)
        return PublicError(409, "RIDER_INELIGIBLE", "Rider cannot accept this offer")

    offer.status = OfferStatus.ACCEPTED
    offer.accepted_at = offer.resolved_at = now
    assignment = DeliveryAssignment(
        id=uuid4(),
        order_id=order.id,
        rider_id=rider_id,
        accepted_offer_id=offer.id,
        state=AssignmentState.ACTIVE,
        accepted_at=now,
    )
    session.add(assignment)
    advisory: dict[str, object] = {}
    if settings.enable_route_batching:
        await session.flush()
        plan = await read_route(session, settings, rider_id, pair_only=True)
        if plan.active_assignment_count == 2:
            advisory["accepted_route"] = {
                "classification": plan.classification,
                "reason": plan.reason,
                "baseline_distance_meters": plan.baseline_distance_meters,
                "distance_saved_meters": plan.distance_saved_meters,
            }
    record_decision(
        session,
        order,
        offer,
        "dispatch.offer_accepted",
        now,
        attempt=job.attempts,
        assignment_id=assignment.id,
        advisory=advisory,
    )
    # Flush the conversion before completing the job, with both steps in the same transaction.
    await session.flush()
    complete_accepted_job(job)
    return accepted_result(assignment, order.status)
