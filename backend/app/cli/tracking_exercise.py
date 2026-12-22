"""Run a tracking smoke or sustained workload on an isolated local Compose stack."""

import argparse
import asyncio
import json
import os
from collections import Counter, defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from math import ceil
from time import perf_counter
from uuid import UUID

from httpx import AsyncClient, Limits, Timeout
from redis.asyncio import Redis
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli.dispatch_http import (
    CENTER,
    auth,
    go_ready,
    list_offers,
    parallel,
    pay,
    ping,
    place,
    prepare,
    require,
    restaurant_accept,
    send_acceptance,
    set_rider_status,
)
from app.cli.exercise_data import remove_exercise_data
from app.cli.tracking_http import Event, matching, read_sse
from app.core.config import Settings
from app.core.resources import make_redis
from app.db.engine import make_engine
from app.evaluation.schemas import EvaluationResponse, IssuedActor
from app.orders.models import OrderEvent
from app.orders.policy import OrderStatus
from app.realtime.notifications import channel_name


@asynccontextmanager
async def stream(
    client: AsyncClient, owner: IssuedActor, order: UUID, cursor: int | None = None
) -> AsyncIterator[AsyncIterator[Event]]:
    headers = auth(owner)
    if cursor is not None:
        headers["Last-Event-ID"] = str(cursor)
    async with client.stream("GET", f"/api/orders/{order}/track", headers=headers) as response:
        require(response, 200, "Open track")
        assert response.headers["content-type"].startswith("text/event-stream")
        yield read_sse(response)


async def accept_observed(client: AsyncClient, rider: IssuedActor, order: UUID) -> None:
    async with asyncio.timeout(30):
        while True:
            for offer in await list_offers(client, rider):
                if order == offer.order_id:
                    require(await send_acceptance(client, rider, offer.offer_id), 200, "Accept")
                    return
            await asyncio.sleep(0.2)


async def docker(*args: str) -> str:
    process = await asyncio.create_subprocess_exec(
        "docker", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    async with asyncio.timeout(25):
        output, _ = await process.communicate()
    if process.returncode != 0:
        raise RuntimeError(f"Docker {args[0]} failed for the isolated tracking Redis")
    return output.decode().strip()


@asynccontextmanager
async def tracking_outage(enabled: bool) -> AsyncIterator[None]:
    if not enabled:
        yield
        return
    name = "tomato-phase5-redis"
    marker = await docker("inspect", "--format", '{{index .Config.Labels "tomato.exercise"}}', name)
    if marker != "phase5":
        raise RuntimeError("Expected a dedicated Redis container with the phase5 exercise label")
    await docker("stop", name)
    try:
        yield
    finally:
        await docker("start", name)


async def pending(sessions: async_sessionmaker[AsyncSession], order: UUID) -> int:
    async with sessions() as session:
        return (
            await session.scalars(
                select(func.count())
                .select_from(OrderEvent)
                .where(OrderEvent.order_id == order, OrderEvent.published_at.is_(None))
            )
        ).one()


async def smoke(
    client: AsyncClient,
    sessions: async_sessionmaker[AsyncSession],
    actors: EvaluationResponse,
    secret: bytes,
    outage: bool,
) -> None:
    (owner,), (restaurant,), (rider,) = actors.customers, actors.restaurants, actors.riders
    order = await place(client, owner, restaurant)
    async with asyncio.timeout(75):
        async with stream(client, owner, order) as events:
            initial = await anext(events)
            assert initial.kind == "snapshot" and initial.data["status"] == "PLACED"
            assert initial.data["rider_id"] is None and initial.data["eta_seconds"] is None
            await pay(client, order, secret)
            await restaurant_accept(client, restaurant, order)
            await ping(client, rider, 0.018)
            await go_ready(client, restaurant, order)
            await accept_observed(client, rider, order)
            assigned = await matching(
                events, lambda e: e.kind == "snapshot" and e.data["rider_id"] == str(rider.id)
            )
            cursor = assigned.data["order_version"]
            eta_before = assigned.data["eta_seconds"]
            moved = assigned
            for offset in (0.011, 0.005):

                def newer(event: Event, watermark: int = moved.data["location_revision"]) -> bool:
                    return event.kind == "location" and event.data["location_revision"] > watermark

                await ping(client, rider, offset)
                moved = await matching(events, newer)
            assert moved.data["eta_seconds"] < eta_before
            await set_rider_status(client, rider, order, OrderStatus.PICKED_UP)
            picked = await matching(
                events, lambda e: e.kind == "snapshot" and e.data["status"] == "PICKED_UP"
            )
            assert picked.data["eta_seconds"] < moved.data["eta_seconds"]
        async with tracking_outage(outage):
            await ping(client, rider, 0.002)
            # Use the last saved cursor from before pickup to exercise durable replay.
            async with stream(client, owner, order, cursor) as events:
                replay = await matching(
                    events, lambda e: e.kind == "status" and e.data["status"] == "PICKED_UP"
                )
                assert replay.version is not None and replay.version > cursor
                current = await matching(events, lambda e: e.kind == "snapshot")
                assert current.data["location_revision"] > picked.data["location_revision"]
                await set_rider_status(client, rider, order, OrderStatus.DELIVERED)
                terminal = await matching(
                    events, lambda e: e.kind == "snapshot" and e.data["status"] == "DELIVERED"
                )
                assert terminal.data["eta_seconds"] == 0 and terminal.data["location"] is None
                assert terminal.data["rider_id"] is None
                if outage:
                    assert await pending(sessions, order) >= 1
                await ping(client, rider, 0.001)
                assert await anext(events, None) is None
        while True:
            if await pending(sessions, order) == 0:
                break
            await asyncio.sleep(0.2)
    print(
        json.dumps(
            {
                "placed_eta": None,
                "ready_eta_seconds": eta_before,
                "moving_eta_seconds": moved.data["eta_seconds"],
                "picked_up_eta_seconds": picked.data["eta_seconds"],
                "delivered_eta_seconds": 0,
                "replayed_pickup_version": replay.version,
                "recovered_rider_revision": current.data["location_revision"],
                "closed_after_delivery": True,
                "redis_restarted": outage,
                "outbox_drained": True,
            }
        )
    )


def percentiles(samples: list[float]) -> dict[str, float]:
    ordered = sorted(samples)
    return (
        {f"p{p}": round(ordered[ceil(len(ordered) * p / 100) - 1], 2) for p in (50, 95, 99)}
        if ordered
        else {}
    )


async def assign_all(
    client: AsyncClient,
    actors: EvaluationResponse,
    orders: list[UUID],
) -> dict[UUID, IssuedActor]:
    (restaurant,) = actors.restaurants
    assignments: dict[UUID, IssuedActor] = {}

    async def position(rider: IssuedActor) -> None:
        await ping(client, rider, (rider.id.int % 100) * 0.00004)

    async def ready(order: UUID) -> None:
        await go_ready(client, restaurant, order)

    async def poll(rider: IssuedActor) -> None:
        for offer in await list_offers(client, rider):
            response = await send_acceptance(client, rider, offer.offer_id)
            if response.status_code == 409 and response.json()["error"]["code"] == "OFFER_EXPIRED":
                continue
            require(response, 200, "Accept load offer")
            assignments[offer.order_id] = rider

    async with asyncio.timeout(75), asyncio.TaskGroup() as group:
        await parallel(actors.riders, position)
        group.create_task(parallel(orders, ready))
        while len(assignments) < len(orders):
            await parallel(actors.riders, poll)
            if len(assignments) < len(orders):
                await asyncio.sleep(0.25)
    return assignments


async def observe_resources(
    settings: Settings,
    redis: Redis,
    sessions: async_sessionmaker[AsyncSession],
    orders: list[UUID],
    peak: Counter[str],
    stop: asyncio.Event,
) -> None:
    while not stop.is_set():
        async with sessions() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT application_name, count(*), "
                        "count(*) FILTER (WHERE state <> 'idle') FROM pg_stat_activity "
                        "WHERE datname = current_database() AND application_name IN "
                        "('tomato-api','tomato-dispatch','tomato-outbox') GROUP BY application_name"
                    )
                )
            ).all()
            for name, count, busy in rows:
                peak[name] = max(peak[name], count)
                peak[f"{name}_busy"] = max(peak[f"{name}_busy"], busy)
            backlog = (
                await session.scalars(
                    select(func.count())
                    .select_from(OrderEvent)
                    .where(OrderEvent.order_id.in_(orders), OrderEvent.published_at.is_(None))
                )
            ).one()
            peak["outbox_backlog"] = max(peak["outbox_backlog"], backlog)
        [(_, subscriptions)] = await redis.pubsub_numsub(channel_name(settings))
        peak["redis_subscriptions"] = max(peak["redis_subscriptions"], subscriptions)
        info = await redis.info("clients")
        peak["redis_connections"] = max(peak["redis_connections"], info["connected_clients"])
        with suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), 0.5)


def event_ms(event: Event, field: str) -> float:
    return (datetime.now(UTC) - datetime.fromisoformat(event.data[field])).total_seconds() * 1000


async def move_rider(client: AsyncClient, rider: IssuedActor, step: int) -> int:
    response = require(
        await client.post(
            f"/api/riders/{rider.id}/location",
            headers=auth(rider),
            json={**CENTER, "lng": CENTER["lng"] + (step % 12) * 0.0002},
        ),
        200,
        "Post load location",
    )
    payload = response.json()
    assert payload["accepted"]
    return int(payload["revision"])


async def ingest_control(client: AsyncClient, actors: EvaluationResponse) -> None:
    samples: list[float] = []

    async def sample(rider: IssuedActor, step: int) -> None:
        start = perf_counter()
        await move_rider(client, rider, step)
        samples.append((perf_counter() - start) * 1000)

    started = perf_counter()
    loop = asyncio.get_running_loop()
    scheduled = loop.time()
    async with asyncio.timeout(100), asyncio.TaskGroup() as group:
        for step in range(600):
            group.create_task(sample(actors.riders[step % len(actors.riders)], step))
            scheduled += 0.05
            await asyncio.sleep(max(0, scheduled - loop.time()))
    elapsed = perf_counter() - started
    print(
        json.dumps(
            {
                "ingest_control_requests": len(samples),
                "elapsed_seconds": round(elapsed, 2),
                "requests_per_second": round(len(samples) / elapsed, 2),
                "ingest_http_ms": percentiles(samples),
            }
        )
    )


async def workload(
    client: AsyncClient,
    reader_client: AsyncClient,
    settings: Settings,
    redis: Redis,
    sessions: async_sessionmaker[AsyncSession],
    actors: EvaluationResponse,
    secret: bytes,
) -> None:
    (restaurant,) = actors.restaurants

    async def create(owner: IssuedActor) -> UUID:
        return await prepare(client, owner, restaurant, secret)

    orders = await parallel(actors.customers, create)
    assignments = await assign_all(client, actors, orders)
    owners = dict(zip(orders, actors.customers, strict=True))
    opened: dict[UUID, int] = {}
    ready = asyncio.Event()
    stop = asyncio.Event()
    accepted: dict[UUID, int] = {}
    last_revision: dict[UUID, int] = {}
    peak: Counter[str] = Counter()
    counts: Counter[str] = Counter()
    latencies: defaultdict[str, list[float]] = defaultdict(list)
    last_ping_finished = 0.0

    async def listen(order: UUID) -> None:
        async with stream(reader_client, owners[order], order) as events:
            async for event in events:
                if event.kind == "snapshot" and order not in opened:
                    assert event.data["rider_id"] == str(assignments[order].id)
                    opened[order] = event.data["order_version"]
                    last_revision[order] = event.data["location_revision"]
                    if len(opened) == len(orders):
                        ready.set()
                elif event.kind in {"snapshot", "reset", "location", "availability"}:
                    rev = event.data["location_revision"]
                    if rev is not None and event.data["location"] is not None:
                        previous = last_revision[order]
                        if rev < previous or (rev == previous and event.kind == "location"):
                            counts["duplicate_or_regressing"] += 1
                        elif rev > previous:
                            # A durable change and GPS wake can coalesce into a current snapshot.
                            last_revision[order] = rev
                            latencies["location"].append(event_ms(event, "location_timestamp"))
                    if event.data["status"] == "DELIVERED":
                        counts["terminal"] += 1
                        return
                elif event.kind == "status":
                    latencies["status"].append(event_ms(event, "occurred_at"))
        counts["unexpected_disconnects"] += 1

    async def move(order: UUID, step: int) -> None:
        nonlocal last_ping_finished
        rider = assignments[order]
        started = perf_counter()
        revision = await move_rider(client, rider, step)
        last_ping_finished = perf_counter()
        latencies["ingest_http"].append((last_ping_finished - started) * 1000)
        accepted[order] = max(accepted.get(order, 0), revision)
        counts["accepted_pings"] += 1

    async def status(order: UUID, target: OrderStatus) -> None:
        await set_rider_status(client, assignments[order], order, target)

    async def scheduled_pickup() -> None:
        loop = asyncio.get_running_loop()
        scheduled = loop.time()
        async with asyncio.TaskGroup() as pickups:
            for order in orders:
                pickups.create_task(status(order, OrderStatus.PICKED_UP))
                scheduled += 0.3
                await asyncio.sleep(max(0, scheduled - loop.time()))

    async with asyncio.timeout(105), asyncio.TaskGroup() as group:
        readers = [group.create_task(listen(order)) for order in orders]
        await ready.wait()
        group.create_task(observe_resources(settings, redis, sessions, orders, peak, stop))
        started = perf_counter()
        loop = asyncio.get_running_loop()
        scheduled = loop.time()
        async with asyncio.TaskGroup() as pings:
            pings.create_task(scheduled_pickup())
            for index in range(600):
                pings.create_task(move(orders[index % len(orders)], index))
                scheduled += 0.05
                await asyncio.sleep(max(0, scheduled - loop.time()))
        motion_seconds = last_ping_finished - started
        recovery_deadline = loop.time() + 12
        while True:
            missing = sum(last_revision[order] < revision for order, revision in accepted.items())
            if not missing:
                break
            if loop.time() >= recovery_deadline:
                raise AssertionError(f"{missing} streams did not observe their last GPS revision")
            await asyncio.sleep(0.05)
        first = orders[0]
        async with stream(reader_client, owners[first], first, opened[first]) as replay:
            recovered = await matching(
                replay, lambda e: e.kind == "status" and e.data["status"] == "PICKED_UP"
            )
            assert recovered.version is not None and recovered.version > opened[first]
            snapshot = await matching(replay, lambda e: e.kind == "snapshot")
            assert snapshot.data["location_revision"] == accepted[first]
        await parallel(orders, lambda order: status(order, OrderStatus.DELIVERED))
        await asyncio.gather(*readers)
        stop.set()
    print(
        json.dumps(
            {
                "riders": len(actors.riders),
                "streams": len(opened),
                "motion_seconds": round(motion_seconds, 2),
                "location_requests_per_second": round(counts["accepted_pings"] / motion_seconds, 2),
                "accepted_location_requests": counts["accepted_pings"],
                "location_events_observed": len(latencies["location"]),
                "status_events_observed": len(latencies["status"]),
                "missing_terminals": len(orders) - counts["terminal"],
                "duplicate_or_regressing_revisions": counts["duplicate_or_regressing"],
                "unexpected_disconnects": counts["unexpected_disconnects"],
                "reconnect_pickup_and_latest_gps": True,
                "latencies_ms": {name: percentiles(values) for name, values in latencies.items()},
                "resource_peaks": dict(peak),
            }
        )
    )
    assert counts["terminal"] == len(orders) and counts["duplicate_or_regressing"] == 0
    assert counts["unexpected_disconnects"] == 0


async def main(mode: str) -> None:
    settings = Settings.from_environment()
    secret = settings.payment_webhook_secret
    if (
        settings.postgres_db != "tomato_tracking_bench"
        or settings.postgres_host not in {"127.0.0.1", "localhost", "::1"}
        or secret is None
    ):
        raise SystemExit(
            "Use the local tomato_tracking_bench database and a configured webhook secret."
        )
    base_url = f"http://127.0.0.1:{int(os.getenv('API_PORT', '18005'))}"
    engine = make_engine(settings)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    redis = make_redis(settings)
    ids: set[UUID] = set()
    count = 100 if mode in {"load", "ingest"} else 1
    try:
        async with (
            AsyncClient(
                base_url=base_url,
                timeout=12,
                limits=Limits(max_connections=12, keepalive_expiry=2),
                trust_env=False,
            ) as client,
            AsyncClient(
                base_url=base_url,
                timeout=Timeout(12, read=None),
                limits=Limits(max_connections=110),
                trust_env=False,
            ) as readers,
        ):
            result = require(
                await client.post(
                    "/api/eval/actors",
                    json={
                        "riders": count,
                        "customers": count,
                        "restaurants": 1,
                        "near": CENTER,
                        "rider_capacity": 1,
                    },
                ),
                200,
                "Create tracking actors",
            )
            actors = EvaluationResponse.model_validate(result.json())
            ids = {actor.id for actor in [*actors.customers, *actors.riders, *actors.restaurants]}
            payment_key = secret.get_secret_value().encode()
            if mode == "load":
                await workload(client, readers, settings, redis, sessions, actors, payment_key)
            elif mode == "ingest":
                await ingest_control(client, actors)
            else:
                await smoke(client, sessions, actors, payment_key, mode == "outage")
    finally:
        try:
            await remove_exercise_data(sessions, ids)
        finally:
            await redis.aclose()
            await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["smoke", "outage", "load", "ingest"])
    asyncio.run(main(parser.parse_args().mode))
