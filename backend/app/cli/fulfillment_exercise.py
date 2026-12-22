"""Exercise rider fulfillment and sample persisted invariants during load."""

import asyncio
import json
from math import ceil
from time import perf_counter
from uuid import UUID

from httpx import AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.actors.models import RiderProfile
from app.cli.dispatch_http import (
    go_ready,
    list_offers,
    parallel,
    ping,
    require,
    send_acceptance,
    set_rider_status,
)
from app.dispatch.eligibility import ACTIVE_ASSIGNMENTS, occupied_slots, valid_pending_offer
from app.dispatch.models import DeliveryAssignment, OfferStatus, RiderOffer
from app.evaluation.schemas import EvaluationResponse, IssuedActor
from app.orders.models import DispatchJob, Order
from app.orders.policy import OrderStatus


async def delivery_smoke(
    client: AsyncClient,
    sessions: async_sessionmaker[AsyncSession],
    actors: EvaluationResponse,
    orders: list[UUID],
) -> None:
    (rider,) = actors.riders
    (restaurant,) = actors.restaurants
    first, second, waiting = orders

    async def accept_observed(order: UUID) -> None:
        async with asyncio.timeout(25):
            while True:
                offers = await list_offers(client, rider)
                match = next((offer for offer in offers if offer.order_id == order), None)
                if match is not None:
                    require(
                        await send_acceptance(client, rider, match.offer_id), 200, "Accept offer"
                    )
                    return
                await asyncio.sleep(0.15)

    async def occupied() -> int:
        async with sessions() as session:
            return (
                await session.scalars(
                    select(
                        occupied_slots(RiderProfile.actor_id.expression, func.statement_timestamp())
                    ).where(RiderProfile.actor_id == rider.id)
                )
            ).one()

    await ping(client, rider, 0)
    for order in (first, second):
        await go_ready(client, restaurant, order)
        await accept_observed(order)
    assert await occupied() == 2
    await go_ready(client, restaurant, waiting)

    async with asyncio.timeout(10):
        while True:
            assert not await list_offers(client, rider)
            async with sessions() as session:
                attempted = await session.scalar(
                    select(DispatchJob.attempts).where(
                        DispatchJob.order_id == waiting,
                        DispatchJob.state == "PENDING",
                        DispatchJob.attempts > 0,
                        DispatchJob.run_after > func.statement_timestamp(),
                    )
                )
            if attempted:
                break
            await asyncio.sleep(0.15)

    await ping(client, rider, 0.00001)
    await set_rider_status(client, rider, first, OrderStatus.PICKED_UP)
    assert await occupied() == 2
    assert not await list_offers(client, rider)
    await set_rider_status(client, rider, first, OrderStatus.DELIVERED)
    await accept_observed(waiting)
    assert await occupied() == 2
    for order in (second, waiting):
        await set_rider_status(client, rider, order, OrderStatus.PICKED_UP)
        await set_rider_status(client, rider, order, OrderStatus.DELIVERED)
    assert await occupied() == 0

    async with sessions() as session:
        delivered = (await session.scalars(select(Order).where(Order.id.in_(orders)))).all()
        assert len(delivered) == 3 and all(row.status is OrderStatus.DELIVERED for row in delivered)
        assignments = (
            await session.scalars(
                select(DeliveryAssignment).where(DeliveryAssignment.order_id.in_(orders))
            )
        ).all()
        assert len(assignments) == 3 and all(row.delivered_at is not None for row in assignments)
        completed_jobs = await session.scalar(
            select(func.count())
            .select_from(DispatchJob)
            .where(DispatchJob.order_id.in_(orders), DispatchJob.state == "DONE")
        )
        assert completed_jobs == len(orders)
        assert not await session.scalar(
            select(RiderOffer.id)
            .where(RiderOffer.order_id.in_(orders), valid_pending_offer(func.statement_timestamp()))
            .limit(1)
        )
        original = next(row for row in assignments if row.order_id == first)
        initial = next(row for row in delivered if row.id == first)
        original_offer = await session.get_one(RiderOffer, original.accepted_offer_id)
        resumed = (
            await session.scalars(select(RiderOffer).where(RiderOffer.order_id == waiting))
        ).one()
        assert initial.ready_at is not None and original.picked_up_at is not None
        assert original.delivered_at is not None and resumed.created_at >= original.delivered_at
        transitions = (
            ("ready_to_offer", initial.ready_at, original_offer.created_at),
            ("offer_to_acceptance", original_offer.created_at, original.accepted_at),
            ("acceptance_to_pickup", original.accepted_at, original.picked_up_at),
            ("pickup_to_delivery", original.picked_up_at, original.delivered_at),
            ("release_to_next_offer", original.delivered_at, resumed.created_at),
        )
        print(
            json.dumps(
                {
                    "delivered": len(delivered),
                    "queued_order_exercised": bool(attempted),
                    **{
                        f"{name}_ms": round((end - start).total_seconds() * 1000, 2)
                        for name, start, end in transitions
                    },
                    "remaining_occupied_slots": await occupied(),
                    "completed_jobs": completed_jobs,
                    "remaining_queued_orders": 0,
                }
            )
        )


async def invariant_sample(
    sessions: async_sessionmaker[AsyncSession], riders: list[UUID], orders: list[UUID]
) -> tuple[int, int, int]:
    now = func.statement_timestamp()
    capacity_violations = (
        select(func.count())
        .select_from(RiderProfile)
        .where(
            RiderProfile.actor_id.in_(riders),
            occupied_slots(RiderProfile.actor_id.expression, now) > RiderProfile.capacity,
        )
        .scalar_subquery()
    )
    # Count the entire assignment history as well as simultaneous claims for each scoped order.
    duplicates = (
        select(DeliveryAssignment.order_id)
        .where(DeliveryAssignment.order_id.in_(orders))
        .group_by(DeliveryAssignment.order_id)
        .having(func.count() > 1)
        .subquery()
    )
    claims = (
        select(DeliveryAssignment.order_id)
        .where(
            DeliveryAssignment.order_id.in_(orders),
            DeliveryAssignment.state.in_(ACTIVE_ASSIGNMENTS),
        )
        .union_all(
            select(RiderOffer.order_id).where(
                RiderOffer.order_id.in_(orders),
                valid_pending_offer(now),
            )
        )
        .subquery()
    )
    overlapping = (
        select(claims.c.order_id).group_by(claims.c.order_id).having(func.count() > 1).subquery()
    )
    async with sessions() as session:
        capacity, duplicate, overlap = (
            (
                await session.execute(
                    select(
                        capacity_violations,
                        select(func.count()).select_from(duplicates).scalar_subquery(),
                        select(func.count()).select_from(overlapping).scalar_subquery(),
                    )
                )
            )
            .one()
            ._tuple()
        )
        return capacity, duplicate, overlap


def percentiles(samples: list[float]) -> dict[str, float]:
    ordered = sorted(samples)
    return (
        {f"p{p}": round(ordered[ceil(len(ordered) * p / 100) - 1], 2) for p in (50, 95, 99)}
        if ordered
        else {}
    )


async def fulfillment_load(
    client: AsyncClient,
    sessions: async_sessionmaker[AsyncSession],
    actors: EvaluationResponse,
    orders: list[UUID],
    started: float,
) -> None:
    (restaurant,) = actors.restaurants
    rider_ids = [rider.id for rider in actors.riders]
    stop = asyncio.Event()
    position_rounds = 0
    acceptance_ms: list[float] = []
    observations: list[tuple[int, int, int]] = []

    async def refresh(offset: int) -> None:
        nonlocal position_rounds

        async def position(index: int) -> None:
            await ping(client, actors.riders[index], (index + offset) * 0.000015)

        await parallel(list(range(len(rider_ids))), position)
        position_rounds += 1

    async def move() -> None:
        step = 1
        while not stop.is_set():
            await refresh(step % 7)
            step += 1
            try:
                await asyncio.wait_for(stop.wait(), timeout=5)
            except TimeoutError:
                continue

    async def observe() -> None:
        while not stop.is_set():
            observations.append(await invariant_sample(sessions, rider_ids, orders))
            await asyncio.sleep(0.15)

    async def ready(order: UUID) -> None:
        await go_ready(client, restaurant, order)

    async def consume(rider: IssuedActor) -> list[UUID]:
        completed = []
        for offer in await list_offers(client, rider):
            start = perf_counter()
            response = await send_acceptance(client, rider, offer.offer_id)
            if response.status_code == 409 and response.json()["error"]["code"] == "OFFER_EXPIRED":
                continue
            require(response, 200, "Accept offer")
            acceptance_ms.append((perf_counter() - start) * 1000)
            await set_rider_status(client, rider, offer.order_id, OrderStatus.PICKED_UP)
            await set_rider_status(client, rider, offer.order_id, OrderStatus.DELIVERED)
            completed.append(offer.order_id)
        return completed

    await refresh(0)
    done: set[UUID] = set()
    async with asyncio.timeout(180), asyncio.TaskGroup() as group:
        group.create_task(move())
        group.create_task(observe())
        group.create_task(parallel(orders, ready))
        while done != set(orders):
            for batch in await parallel(actors.riders, consume):
                assert done.isdisjoint(batch)
                done.update(batch)
            if len(done) < len(orders):
                await asyncio.sleep(0.2)
        stop.set()
    elapsed = perf_counter() - started

    observations.append(await invariant_sample(sessions, rider_ids, orders))
    capacity, duplicate, overlap = (
        max(sample[index] for sample in observations) for index in range(3)
    )
    async with sessions() as session:
        ready_at = dict(
            (await session.execute(select(Order.id, Order.ready_at).where(Order.id.in_(orders))))
            .tuples()
            .all()
        )
        offers = (
            await session.scalars(
                select(RiderOffer)
                .where(RiderOffer.order_id.in_(orders))
                .order_by(RiderOffer.created_at)
            )
        ).all()
        assignments = (
            await session.scalars(
                select(DeliveryAssignment).where(DeliveryAssignment.order_id.in_(orders))
            )
        ).all()
        queued = await session.scalar(
            select(func.count())
            .select_from(DispatchJob)
            .where(DispatchJob.order_id.in_(orders), DispatchJob.state != "DONE")
        )
        worker_failures = await session.scalar(
            select(func.count())
            .select_from(DispatchJob)
            .where(DispatchJob.order_id.in_(orders), DispatchJob.last_failure_code.is_not(None))
        )
        worker_connections = await session.scalar(
            select(func.count())
            .select_from(text("pg_stat_activity"))
            .where(text("application_name = 'tomato-dispatch' AND datname = current_database()"))
        )

    first_offer_ms: dict[UUID, float] = {}
    for offer in offers:
        ready_time = ready_at[offer.order_id]
        assert ready_time is not None
        first_offer_ms.setdefault(
            offer.order_id, (offer.created_at - ready_time).total_seconds() * 1000
        )
    release_ms = []
    for assignment in assignments:
        delivered = assignment.delivered_at
        assert delivered is not None
        following = next(
            (
                offer
                for offer in offers
                if offer.rider_id == assignment.rider_id and offer.created_at >= delivered
            ),
            None,
        )
        if following is not None:
            release_ms.append((following.created_at - delivered).total_seconds() * 1000)

    print(
        json.dumps(
            {
                "riders": len(rider_ids),
                "orders": len(orders),
                "location_refresh_rounds": position_rounds,
                "duration_s": round(elapsed, 2),
                "successful_assignments": len(assignments),
                "completed_deliveries": len(done),
                "duplicate_assignments": duplicate,
                "maximum_capacity_violations": capacity,
                "maximum_overlapping_claims": overlap,
                "invariant_observations": len(observations),
                "expired_offers": sum(offer.status is OfferStatus.EXPIRED for offer in offers),
                "remaining_queued_orders": queued,
                "jobs_with_failure_code": worker_failures,
                "observed_worker_connections": worker_connections,
                "ready_to_first_offer_ms": percentiles(list(first_offer_ms.values())),
                "acceptance_http_ms": percentiles(acceptance_ms),
                "release_to_next_offer_ms": percentiles(release_ms),
                "release_to_next_offer_samples": len(release_ms),
            }
        )
    )
    assert len(assignments) == len(acceptance_ms) == len(done) == len(first_offer_ms) == len(orders)
    assert capacity == duplicate == overlap == queued == worker_failures == 0 and release_ms
