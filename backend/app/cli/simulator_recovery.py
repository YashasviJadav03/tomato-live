"""Exercise contention, real expiry and rider reconnect on the isolated simulator API."""

import argparse
import asyncio
import json
from uuid import UUID

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli.dispatch_http import (
    CENTER,
    go_ready,
    list_offers,
    ping,
    prepare,
    require,
    send_acceptance,
    set_rider_status,
)
from app.cli.exercise_data import remove_exercise_data
from app.cli.tracking_exercise import stream
from app.cli.tracking_http import matching
from app.core.config import Settings
from app.db.engine import make_engine
from app.dispatch.models import OfferStatus, RiderOffer
from app.evaluation.schemas import EvaluationResponse
from app.orders.policy import OrderStatus


async def main(port: int) -> None:
    settings = Settings.from_environment()
    key = settings.payment_webhook_secret
    if (
        settings.postgres_db != "tomato_simulator_bench"
        or settings.postgres_host != "127.0.0.1"
        or not key
    ):
        raise SystemExit(
            "Use the isolated loopback tomato_simulator_bench database and mock payment secret"
        )
    engine = make_engine(settings)
    sessions = async_sessionmaker(engine)
    ids: set[UUID] = set()
    try:
        async with AsyncClient(
            base_url=f"http://127.0.0.1:{port}",
            timeout=20,
            trust_env=False,
        ) as client:
            actors = EvaluationResponse.model_validate(
                require(
                    await client.post(
                        "/api/eval/actors",
                        json={
                            "riders": 2,
                            "customers": 1,
                            "restaurants": 1,
                            "near": CENTER,
                            "rider_capacity": 1,
                        },
                    ),
                    200,
                    "Provision recovery actors",
                ).json()
            )
            ids = {actor.id for actor in [*actors.riders, *actors.customers, *actors.restaurants]}
            first, second = actors.riders
            owner, restaurant = actors.customers[0], actors.restaurants[0]
            orders = [
                await prepare(client, owner, restaurant, key.get_secret_value().encode())
                for _ in range(2)
            ]
            await ping(client, first, 0)
            await asyncio.gather(*(go_ready(client, restaurant, order) for order in orders))
            async with asyncio.timeout(15):
                while True:
                    offers = await list_offers(client, first)
                    if offers:
                        (original,) = offers
                        break
                    await asyncio.sleep(0.25)
            async with asyncio.timeout(40):
                while True:
                    assert len(await list_offers(client, first)) <= 1
                    async with sessions() as session:
                        row = await session.get_one(RiderOffer, original.offer_id)
                        if row.status is OfferStatus.EXPIRED:
                            lifetime = (row.expires_at - row.created_at).total_seconds()
                            break
                    await asyncio.sleep(0.35)
            assert lifetime == 30
            late = require(
                await send_acceptance(client, first, original.offer_id), 409, "Late accept"
            )
            assert late.json()["error"]["code"] == "OFFER_EXPIRED"

            await ping(client, second, 0.001)
            completed: set[UUID] = set()
            async with asyncio.timeout(115):
                while len(completed) < 2:
                    for rider in actors.riders:
                        for offer in await list_offers(client, rider):
                            if offer.order_id not in orders or offer.order_id in completed:
                                continue
                            accepted = require(
                                await send_acceptance(client, rider, offer.offer_id),
                                200,
                                "Accept live offer",
                            ).json()
                            duplicate = require(
                                await send_acceptance(client, rider, offer.offer_id),
                                200,
                                "Replay acceptance",
                            ).json()
                            assert accepted["assignment_id"] == duplicate["assignment_id"]
                            if not completed:
                                async with stream(client, owner, offer.order_id) as events:
                                    offline = await matching(
                                        events,
                                        lambda event: (
                                            event.kind in {"snapshot", "availability"}
                                            and event.data.get("rider_online") is False
                                        ),
                                    )
                                    assert offline.data["location"] is None
                                    await ping(client, rider, 0.002)
                                    online = await matching(
                                        events,
                                        lambda event: (
                                            event.kind == "availability"
                                            and event.data["rider_online"]
                                        ),
                                    )
                                    assert online.data["location"] is not None
                                await ping(client, first, 0)
                                await ping(client, second, 0.001)
                            await set_rider_status(
                                client, rider, offer.order_id, OrderStatus.PICKED_UP
                            )
                            await set_rider_status(
                                client, rider, offer.order_id, OrderStatus.DELIVERED
                            )
                            completed.add(offer.order_id)
                    if len(completed) < 2:
                        await asyncio.sleep(0.3)
            async with sessions() as session:
                replacement = await offered_history(session, original.order_id, original.offer_id)
                assert replacement is not None
                print(
                    json.dumps(
                        {
                            "delivered": len(completed),
                            "offer_lifetime_seconds": lifetime,
                            "late_http": 409,
                            "expiry_to_accepted_replacement_ms": round(
                                (replacement.created_at - row.expires_at).total_seconds() * 1000, 2
                            ),
                            "duplicate_acceptance_preserved_assignment": True,
                            "offline_and_reconnected": True,
                        }
                    )
                )
    finally:
        try:
            await remove_exercise_data(sessions, ids)
        finally:
            await engine.dispose()


async def offered_history(session: AsyncSession, order: UUID, previous: UUID) -> RiderOffer | None:
    result = await session.scalars(
        select(RiderOffer).where(
            RiderOffer.order_id == order,
            RiderOffer.id != previous,
            RiderOffer.status == OfferStatus.ACCEPTED,
        )
    )
    return result.one_or_none()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18010)
    args = parser.parse_args()
    asyncio.run(main(args.port))
