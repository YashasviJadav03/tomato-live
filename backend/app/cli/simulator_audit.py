"""Read-only audit scoped to one simulator run."""

from collections import Counter
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.cli.fulfillment_exercise import percentiles
from app.dispatch.models import DeliveryAssignment, OfferStatus, RiderOffer
from app.orders.models import DispatchJob, Order, OrderEvent, OrderStatusHistory
from app.orders.policy import OrderStatus
from app.payments.models import PaymentEvent

LIFECYCLE = (
    OrderStatus.PLACED,
    OrderStatus.ACCEPTED,
    OrderStatus.READY,
    OrderStatus.PICKED_UP,
    OrderStatus.DELIVERED,
)


async def sample_operations(session: AsyncSession, orders: list[UUID]) -> dict[str, int]:
    rows = await session.execute(
        text(
            "SELECT application_name, count(*) FROM pg_stat_activity "
            "WHERE datname = current_database() AND application_name IN "
            "('tomato-api','tomato-dispatch','tomato-outbox') GROUP BY application_name"
        )
    )
    counts = {name: count for name, count in rows}
    counts["queued"] = (
        await session.scalars(
            select(func.count())
            .select_from(DispatchJob)
            .where(DispatchJob.order_id.in_(orders), DispatchJob.state.in_(("PENDING", "LEASED")))
        )
    ).one()
    counts["outbox_unpublished"] = (
        await session.scalars(
            select(func.count())
            .select_from(OrderEvent)
            .where(OrderEvent.order_id.in_(orders), OrderEvent.published_at.is_(None))
        )
    ).one()
    return counts


async def audit(session: AsyncSession, ids: list[UUID]) -> dict[str, object]:
    orders = (await session.scalars(select(Order).where(Order.id.in_(ids)))).all()
    offers = (
        await session.scalars(
            select(RiderOffer).where(RiderOffer.order_id.in_(ids)).order_by(RiderOffer.created_at)
        )
    ).all()
    assignments = (
        await session.scalars(
            select(DeliveryAssignment).where(DeliveryAssignment.order_id.in_(ids))
        )
    ).all()
    jobs = (await session.scalars(select(DispatchJob).where(DispatchJob.order_id.in_(ids)))).all()
    events = await session.scalars(select(OrderEvent).where(OrderEvent.order_id.in_(ids)))
    pressures: Counter[str] = Counter()
    pressure_ms: list[float] = []
    saved: list[float] = []
    for event in events:
        pressure = event.payload.get("pressure")
        if isinstance(pressure, dict):
            pressures[str(pressure["surge_level"])] += 1
            pressure_ms.append(float(pressure["query_ms"]))
        route = event.payload.get("accepted_route")
        if isinstance(route, dict) and route.get("classification") == "BATCHED":
            saved.append(float(route["distance_saved_meters"]))
    first: dict[UUID, RiderOffer] = {}
    for offer in offers:
        first.setdefault(offer.order_id, offer)
    ready = {order.id: order.ready_at for order in orders}
    databases_ms = [
        (offer.created_at - timestamp).total_seconds() * 1000
        for order_id, offer in first.items()
        if (timestamp := ready.get(order_id)) is not None
    ]
    accepted = {row.id: row for row in offers if row.status is OfferStatus.ACCEPTED}
    assigned_offer_ids = {row.accepted_offer_id for row in assignments}
    assigned_orders = {row.order_id for row in assignments}
    terminal = [order for order in orders if order.delivered_at is not None]
    history = await session.scalars(
        select(OrderStatusHistory)
        .where(OrderStatusHistory.order_id.in_(ids))
        .order_by(OrderStatusHistory.version)
    )
    statuses: dict[UUID, list[OrderStatus]] = {order.id: [] for order in orders}
    for entry in history:
        statuses[entry.order_id].append(entry.new_status)
    payments = await session.scalars(select(PaymentEvent).where(PaymentEvent.order_id.in_(ids)))
    paid = {payment.order_id: payment for payment in payments}
    bad = (
        len(set(ids) - {order.id for order in orders})
        + len(set(accepted) ^ assigned_offer_ids)
        + sum(row.picked_up_at is not None and row.id not in assigned_orders for row in orders)
        + sum(
            row.accepted_at is None or row.accepted_at >= row.expires_at
            for row in accepted.values()
        )
        + sum(
            row.picked_up_at is None
            or (row.delivered_at is not None and row.picked_up_at > row.delivered_at)
            for row in terminal
        )
    )
    history_mismatches = sum(
        tuple(statuses[order.id]) != LIFECYCLE[: LIFECYCLE.index(order.status) + 1]
        if order.status in LIFECYCLE
        else True
        for order in orders
    )
    payment_mismatches = sum(
        (payment := paid.get(order.id)) is None
        or payment.amount != order.total
        or payment.received_at > order.accepted_at
        for order in orders
        if order.accepted_at is not None
    )
    expired = [offer for offer in offers if offer.status is OfferStatus.EXPIRED]
    replacement_ms = []
    for old in expired:
        replacement = next(
            (
                new
                for new in offers
                if new.order_id == old.order_id and new.created_at >= old.expires_at
            ),
            None,
        )
        if replacement is not None:
            replacement_ms.append((replacement.created_at - old.expires_at).total_seconds() * 1000)
    released_ms = []
    for assigned in assignments:
        released = assigned.delivered_at
        if released is not None:
            following = next(
                (o for o in offers if o.rider_id == assigned.rider_id and o.created_at >= released),
                None,
            )
            if following is not None:
                released_ms.append((following.created_at - released).total_seconds() * 1000)
    return {
        "ready_to_first_offer_db_ms": percentiles(databases_ms),
        "expiry_to_replacement_db_ms": percentiles(replacement_ms),
        "release_to_next_offer_db_ms": percentiles(released_ms),
        "expired_offers": len(expired),
        "job_attempts": sum(job.attempts for job in jobs),
        "remaining_jobs": sum(job.state in {"PENDING", "LEASED"} for job in jobs),
        "failed_jobs": sum(job.state == "FAILED" for job in jobs),
        "jobs_with_failure_code": sum(job.last_failure_code is not None for job in jobs),
        "assignment_and_lifecycle_mismatches": bad,
        "status_history_mismatches": history_mismatches,
        "payment_mismatches": payment_mismatches,
        "pressure_levels": dict(pressures),
        "pressure_query_ms": percentiles(pressure_ms),
        "batch_acceptance_decisions": len(saved),
        "estimated_batch_savings_meters": round(sum(saved), 2),
    }
