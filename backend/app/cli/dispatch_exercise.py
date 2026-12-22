"""Run the real timeout smoke or a 100-order dispatch workload on an isolated local stack."""

import argparse
import asyncio
import hmac
import json
import os
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from math import ceil
from time import perf_counter, time
from uuid import UUID, uuid4

from httpx import AsyncClient, Response
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.actors.models import Actor
from app.core.config import Settings
from app.db.engine import make_engine
from app.dispatch.eligibility import valid_pending_offer
from app.dispatch.models import DeliveryAssignment, OfferStatus, RiderOffer
from app.evaluation.schemas import EvaluationResponse, IssuedActor
from app.orders.models import (
    DispatchJob,
    Order,
    OrderEvent,
    OrderIdempotency,
    OrderItem,
    OrderStatusHistory,
)
from app.payments.models import PaymentEvent

CENTER = {"lat": 23.0225, "lng": 72.5714}


def require(response: Response, code: int, operation: str) -> Response:
    if response.status_code != code:
        raise RuntimeError(f"{operation} returned HTTP {response.status_code}, expected {code}")
    return response


def auth(actor: IssuedActor) -> dict[str, str]:
    return {"Authorization": f"Bearer {actor.token}"}


async def parallel[T, R](items: Sequence[T], send: Callable[[T], Awaitable[R]]) -> list[R]:
    slots = asyncio.Semaphore(12)

    async def limited(item: T) -> R:
        async with slots:
            return await send(item)

    return await asyncio.gather(*(limited(item) for item in items))


async def prepare(
    client: AsyncClient,
    customer: IssuedActor,
    restaurant: IssuedActor,
    secret: bytes,
) -> UUID:
    created = require(
        await client.post(
            "/api/orders",
            headers={
                **auth(customer),
                "Idempotency-Key": uuid4().hex,
            },
            json={"restaurant_id": str(restaurant.id), "delivery_location": CENTER, "total": 100},
        ),
        201,
        "Create order",
    )
    order_id = UUID(created.json()["id"])
    raw = json.dumps(
        {
            "id": uuid4().hex,
            "type": "payment.succeeded",
            "data": {"order_id": str(order_id), "amount": 100},
        }
    ).encode()
    stamp = str(int(time()))
    digest = hmac.digest(secret, stamp.encode() + b"." + raw, "sha256").hex()
    require(
        await client.post(
            "/api/payments/webhook",
            content=raw,
            headers={
                "X-Signature": f"t={stamp},v1={digest}",
            },
        ),
        200,
        "Pay order",
    )
    require(
        await client.post(
            f"/api/orders/{order_id}/status", headers=auth(restaurant), json={"status": "ACCEPTED"}
        ),
        200,
        "Accept order",
    )
    return order_id


async def ping(client: AsyncClient, rider: IssuedActor, offset: float) -> None:
    require(
        await client.post(
            f"/api/riders/{rider.id}/location",
            headers=auth(rider),
            json={**CENTER, "lng": CENTER["lng"] + offset},
        ),
        200,
        "Ping",
    )


async def go_ready(client: AsyncClient, restaurant: IssuedActor, order: UUID) -> None:
    require(
        await client.post(
            f"/api/orders/{order}/status", headers=auth(restaurant), json={"status": "READY"}
        ),
        200,
        "Mark READY",
    )


async def offered_to(client: AsyncClient, rider: IssuedActor, order: UUID) -> bool:
    response = require(
        await client.get(f"/api/riders/{rider.id}/offers", headers=auth(rider)), 200, "List offers"
    )
    return any(item["order_id"] == str(order) for item in response.json()["offers"])


async def smoke(
    client: AsyncClient,
    sessions: async_sessionmaker[AsyncSession],
    actors: EvaluationResponse,
    order: UUID,
) -> None:
    async def refresh() -> None:
        for index, rider in enumerate(actors.riders):
            await ping(client, rider, index * 0.002)

    await refresh()
    await go_ready(client, actors.restaurants[0], order)
    print("Order payment and restaurant acceptance succeeded. READY HTTP 200.")
    first_seen = False
    refreshed = perf_counter()
    async with asyncio.timeout(55):
        while True:
            nearest, next_rider, farthest = [
                await offered_to(client, rider, order) for rider in actors.riders
            ]
            assert not farthest
            if not first_seen:
                assert not next_rider
                first_seen = nearest
            elif next_rider:
                assert not nearest
                break
            if perf_counter() - refreshed >= 5:
                await refresh()
                refreshed = perf_counter()
            await asyncio.sleep(0.2)

    async with sessions() as session:
        state = await session.get_one(Order, order)
        old, new = list(
            await session.scalars(
                select(RiderOffer)
                .where(RiderOffer.order_id == order)
                .order_by(RiderOffer.created_at)
            )
        )
        assert old.status is OfferStatus.EXPIRED and new.status is OfferStatus.PENDING
        assert old.resolved_at is not None and state.ready_at is not None
        assert (old.rider_id, new.rider_id) == (actors.riders[0].id, actors.riders[1].id)
        assert (old.expires_at - old.created_at).total_seconds() == 30
        assert new.created_at >= old.expires_at
        print(
            json.dumps(
                {
                    "ready_to_first_offer_ms": round(
                        (old.created_at - state.ready_at).total_seconds() * 1000, 2
                    ),
                    "offer_lifetime_seconds": (old.expires_at - old.created_at).total_seconds(),
                    "expiry_to_resolution_ms": round(
                        (old.resolved_at - old.expires_at).total_seconds() * 1000, 2
                    ),
                    "expiry_to_reassignment_ms": round(
                        (new.created_at - old.expires_at).total_seconds() * 1000, 2
                    ),
                    "valid_pending_offers": 1,
                }
            )
        )


async def benchmark(
    client: AsyncClient,
    sessions: async_sessionmaker[AsyncSession],
    actors: EvaluationResponse,
    orders: list[UUID],
) -> None:
    async def position(index: int) -> None:
        await ping(client, actors.riders[index], index * 0.000015)

    async def ready(order: UUID) -> None:
        await go_ready(client, actors.restaurants[0], order)

    await parallel(list(range(len(actors.riders))), position)
    await parallel(orders, ready)
    async with asyncio.timeout(45):
        while True:
            async with sessions() as session:
                count = await session.scalar(
                    select(func.count(func.distinct(RiderOffer.order_id))).where(
                        RiderOffer.order_id.in_(orders)
                    )
                )
            if count == len(orders):
                break
            await asyncio.sleep(0.15)
    async with sessions() as session:
        rows = (
            await session.execute(
                select(Order.id, Order.ready_at, func.min(RiderOffer.created_at))
                .join(RiderOffer, RiderOffer.order_id == Order.id)
                .where(Order.id.in_(orders))
                .group_by(Order.id)
            )
        ).all()
        latencies = sorted(
            (offered - ready_at).total_seconds() * 1000 for _, ready_at, offered in rows
        )
        seconds = (max(row[2] for row in rows) - min(row[1] for row in rows)).total_seconds()
        offers = list(
            await session.scalars(select(RiderOffer).where(RiderOffer.order_id.in_(orders)))
        )
        pending = (
            await session.execute(
                select(RiderOffer.order_id, RiderOffer.rider_id).where(
                    RiderOffer.order_id.in_(orders),
                    valid_pending_offer(func.statement_timestamp()),
                )
            )
        ).all()
        per_rider = Counter(rider for _, rider in pending)
        per_order = Counter(order for order, _ in pending)
        violations = sum(count > 2 for count in per_rider.values())
        duplicates = sum(count > 1 for count in per_order.values())
        due = await session.scalar(
            select(func.count())
            .select_from(DispatchJob)
            .where(
                DispatchJob.order_id.in_(orders),
                DispatchJob.state == "PENDING",
                DispatchJob.run_after <= func.statement_timestamp(),
            )
        )
        scheduled = await session.scalar(
            select(func.count())
            .select_from(DispatchJob)
            .where(
                DispatchJob.order_id.in_(orders),
                DispatchJob.state == "PENDING",
                DispatchJob.run_after > func.statement_timestamp(),
            )
        )
        failures = await session.scalar(
            select(func.count())
            .select_from(DispatchJob)
            .where(DispatchJob.order_id.in_(orders), DispatchJob.last_failure_code.is_not(None))
        )
        pool = await session.scalar(
            select(func.count())
            .select_from(text("pg_stat_activity"))
            .where(text("application_name = 'tomato-dispatch' AND datname = current_database()"))
        )
        print(
            json.dumps(
                {
                    "riders": len(actors.riders),
                    "orders": len(orders),
                    "created_offers": len(offers),
                    "unique_orders_offered": len(rows),
                    "duplicate_valid_offers": duplicates,
                    "capacity_violations": violations,
                    "first_offers_per_second": round(len(rows) / seconds, 2),
                    **{
                        f"p{p}_ms": round(latencies[ceil(len(latencies) * p / 100) - 1], 2)
                        for p in (50, 95, 99)
                    },
                    "due_jobs": due,
                    "future_jobs": scheduled,
                    "jobs_with_failure_code": failures,
                    "observed_worker_connections": pool,
                }
            )
        )
        assert len(rows) == len(orders) and duplicates == violations == 0


async def main(mode: str) -> None:
    settings = Settings.from_environment()
    secret = settings.payment_webhook_secret
    if (
        settings.postgres_db != "tomato_dispatch_bench"
        or settings.postgres_host not in {"127.0.0.1", "localhost", "::1"}
        or secret is None
        or not secret.get_secret_value()
    ):
        raise SystemExit(
            "Use a local tomato_dispatch_bench database and configured webhook secret."
        )
    engine = make_engine(settings)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    actor_ids: set[UUID] = set()
    try:
        async with AsyncClient(
            base_url=f"http://127.0.0.1:{int(os.getenv('API_PORT', '18004'))}",
            timeout=30,
            trust_env=False,
        ) as client:
            response = require(
                await client.post(
                    "/api/eval/actors",
                    json={
                        "riders": 3 if mode == "smoke" else 100,
                        "restaurants": 1,
                        "customers": 1,
                        "near": CENTER,
                        "rider_capacity": 2,
                    },
                ),
                200,
                "Provision evaluation actors",
            )
            actors = EvaluationResponse.model_validate(response.json())
            actor_ids = {
                actor.id for actor in [*actors.riders, *actors.restaurants, *actors.customers]
            }

            async def create(index: int) -> UUID:
                return await prepare(
                    client,
                    actors.customers[0],
                    actors.restaurants[0],
                    secret.get_secret_value().encode(),
                )

            orders = await parallel(list(range(1 if mode == "smoke" else 100)), create)
            if mode == "smoke":
                await smoke(client, sessions, actors, orders[0])
            else:
                await benchmark(client, sessions, actors, orders)
    finally:
        try:
            if actor_ids:
                async with sessions.begin() as session:
                    owned = list(
                        await session.scalars(
                            select(Order.id)
                            .where(Order.customer_id.in_(actor_ids))
                            .order_by(Order.id)
                            .with_for_update()
                        )
                    )
                    for model in (
                        DeliveryAssignment,
                        RiderOffer,
                        OrderEvent,
                        OrderStatusHistory,
                        OrderIdempotency,
                        OrderItem,
                        PaymentEvent,
                        DispatchJob,
                    ):
                        await session.execute(delete(model).where(model.order_id.in_(owned)))
                    await session.execute(delete(Order).where(Order.id.in_(owned)))
                    await session.execute(delete(Actor).where(Actor.id.in_(actor_ids)))
        finally:
            await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["smoke", "benchmark"])
    asyncio.run(main(parser.parse_args().mode))
