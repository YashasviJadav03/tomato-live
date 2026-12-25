"""Paced, authenticated HTTP workload. Run only against an authorized deployment."""

import argparse
import asyncio
import json
import os
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from random import Random
from urllib.parse import urlsplit
from uuid import UUID

from httpx import AsyncClient, Limits, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli.dispatch_http import (
    CENTER,
    auth,
    go_ready,
    list_offers,
    pay,
    place,
    require,
    restaurant_accept,
    send_acceptance,
    set_rider_status,
)
from app.cli.exercise_data import remove_exercise_data
from app.cli.fulfillment_exercise import invariant_sample, percentiles
from app.cli.simulator_audit import audit, sample_operations
from app.cli.tracking_exercise import event_ms, stream
from app.core.config import Settings
from app.db.engine import make_engine
from app.evaluation.schemas import EvaluationResponse, IssuedActor
from app.orders.policy import OrderStatus

LOOPBACK = {"localhost", "127.0.0.1", "::1"}


class Config(BaseModel):
    url: str = "http://127.0.0.1:18010"
    riders: int = Field(100, ge=1, le=1000)
    restaurants: int = Field(10, ge=1, le=20)
    customers: int = Field(100, ge=2, le=1000)
    orders: int = Field(200, ge=1, le=5000)
    duration: float = Field(80, gt=0, le=3600)
    capacity: int = Field(2, ge=1, le=20)
    gps_interval: float = Field(5, ge=1, le=30)
    poll_interval: float = Field(2, ge=1, le=30)
    concurrency: int = Field(24, ge=1, le=128)
    tracks: int = Field(20, ge=0, le=100)
    support: int = Field(12, ge=0, le=100)
    seed: int = 3103
    drain: float = Field(90, gt=0, le=600)
    local_db: bool = False
    allow_remote: bool = False
    output: Path | None = None

    def check_target(self) -> None:
        url = urlsplit(self.url)
        if (
            not url.hostname
            or url.scheme not in {"http", "https"}
            or url.username is not None
            or url.path not in {"", "/"}
            or url.query
            or url.fragment
        ):
            raise ValueError("Use a base HTTP URL without credentials, path or query")
        if url.hostname not in LOOPBACK and (
            not self.allow_remote or url.scheme != "https" or self.local_db
        ):
            raise ValueError(
                "Remote runs require explicit authorization and HTTPS without database access"
            )


def offsets(count: int, duration: float) -> list[float]:
    return [index * duration / count for index in range(count)]


def passed(counts: Counter[str], orders: int, tracks: int, db: list[int]) -> bool:
    return (
        counts["delivered"] == orders
        and counts["terminal"] == tracks
        and not any(db)
        and not any(
            counts[k]
            for k in ("violations", "support_mismatch", "disconnects", "http_5xx", "unexpected_429")
        )
    )


@dataclass
class Delivery:
    owner: IssuedActor
    pickup: dict[str, float]
    destination: dict[str, float]
    ready: float
    offered: float | None = None
    assigned: float | None = None
    delivered: float | None = None


@dataclass
class Movement:
    origin: dict[str, float]
    target: dict[str, float]
    start: float = 0
    duration: float = 1

    def at(self, now: float) -> dict[str, float]:
        ratio = max(0.0, min(1.0, (now - self.start) / self.duration))
        return {k: value + (self.target[k] - value) * ratio for k, value in self.origin.items()}


async def workload(
    config: Config,
    client: AsyncClient,
    readers: AsyncClient,
    secret: bytes,
    actors: EvaluationResponse,
    pickups: list[dict[str, float]],
    counts: Counter[str],
    sessions: async_sessionmaker[AsyncSession] | None,
) -> dict[str, object]:
    loop = asyncio.get_running_loop()
    start = loop.time()
    end = start + config.duration
    latest_create = start
    rng = Random(config.seed)
    deliveries: dict[UUID, Delivery] = {}
    latency: dict[str, list[float]] = defaultdict(list)
    db_max = [0, 0, 0]
    operation_peaks: Counter[str] = Counter()
    done = asyncio.Event()
    slots = asyncio.Semaphore(config.concurrency)
    # Location and offer reads must leave room in the shared pool for lifecycle writes.
    background_slots = asyncio.Semaphore(
        max(1, config.concurrency - max(2, config.concurrency // 4))
    )
    tracked = min(config.tracks, config.orders)

    async def tracking(order: UUID, owner: IssuedActor, opened: asyncio.Event) -> None:
        last: int | None = None
        rider = None
        try:
            async with stream(readers, owner, order) as events:
                async for event in events:
                    opened.set()
                    if event.kind == "status":
                        latency["status_to_sse_ms"].append(event_ms(event, "occurred_at"))
                    counts["assignment_events"] += event.kind == "assignment"
                    counts["eta_frames"] += event.data.get("eta_seconds") is not None
                    revision = event.data.get("location_revision")
                    if event.data.get("rider_id") != rider:
                        last = None
                        rider = event.data.get("rider_id")
                    if isinstance(revision, int):
                        counts["violations"] += last is not None and revision < last
                        if revision != last and event.data.get("location_timestamp"):
                            latency["gps_to_sse_ms"].append(event_ms(event, "location_timestamp"))
                        last = revision
                    if event.data.get("status") == "DELIVERED":
                        counts["terminal"] += 1
                        return
            counts["disconnects"] += 1
        finally:
            opened.set()

    async def submit(
        index: int,
        restaurant_index: int,
        destination: dict[str, float],
        prep: float,
        group: asyncio.TaskGroup,
    ) -> None:
        nonlocal latest_create
        async with slots:
            restaurant = actors.restaurants[restaurant_index]
            owner = actors.customers[index % config.customers]
            order = await place(client, owner, restaurant, destination=destination)
            latest_create = loop.time()
            counts["created"] += 1
            counts["created_in_window"] += latest_create <= end
            if index < tracked:
                opened = asyncio.Event()
                group.create_task(tracking(order, owner, opened))
                async with asyncio.timeout(20):
                    await opened.wait()
            await pay(client, order, secret)
            counts["paid"] += 1
            await restaurant_accept(client, restaurant, order)
            await asyncio.sleep(prep)
            deliveries[order] = Delivery(owner, pickups[restaurant_index], destination, loop.time())
            await go_ready(client, restaurant, order)
            counts["ready"] += 1

    async def gps(rider: IssuedActor, movement: Movement, fraction: float) -> None:
        next_at = start + fraction * config.gps_interval
        while True:
            await asyncio.sleep(max(0, next_at - loop.time()))
            now = loop.time()
            position = movement.at(now)
            if movement.origin == movement.target:
                position["lng"] += 0.00005 * ((int(now - start) % 5) - 2)
            async with background_slots:
                response = require(
                    await client.post(
                        f"/api/riders/{rider.id}/location", headers=auth(rider), json=position
                    ),
                    200,
                    "GPS",
                )
            if response.json()["accepted"]:
                counts["gps"] += 1
                counts["gps_in_window"] += loop.time() <= end
            latency["gps_http_ms"].append((loop.time() - now) * 1000)
            next_at = max(next_at + config.gps_interval, now)

    async def fulfill(rider: IssuedActor, movement: Movement, queue: asyncio.Queue[UUID]) -> None:
        while True:
            order = await queue.get()
            delivery = deliveries[order]
            for target, status, key in (
                (delivery.pickup, OrderStatus.PICKED_UP, "picked_up"),
                (delivery.destination, OrderStatus.DELIVERED, "delivered"),
            ):
                now = loop.time()
                movement.origin = movement.at(now)
                movement.target = target
                movement.start = now
                movement.duration = config.gps_interval + 0.4
                await asyncio.sleep(movement.duration)
                await set_rider_status(client, rider, order, status)
                counts[key] += 1
            delivery.delivered = loop.time()
            if counts["delivered"] == config.orders:
                done.set()

    async def poll(rider: IssuedActor, queue: asyncio.Queue[UUID], fraction: float) -> None:
        await asyncio.sleep(fraction * config.poll_interval)
        while True:
            async with background_slots:
                offers = await list_offers(client, rider)
            for offer in offers:
                delivery = deliveries.get(offer.order_id)
                if delivery is None:
                    continue
                now = loop.time()
                if delivery.offered is None:
                    delivery.offered = now
                    latency["ready_to_observed_offer_ms"].append((now - delivery.ready) * 1000)
                response = await send_acceptance(client, rider, offer.offer_id)
                if response.status_code == 409:
                    code = response.json()["error"]["code"]
                    if code in {"OFFER_EXPIRED", "OFFER_REVOKED", "RIDER_INELIGIBLE"}:
                        counts[f"accept_{code}"] += 1
                        continue
                require(response, 200, "Accept")
                latency["accept_http_ms"].append((loop.time() - now) * 1000)
                data = response.json()
                if delivery.assigned is not None:
                    counts["violations"] += 1
                    continue
                counts["violations"] += data["order_id"] != str(offer.order_id) or data[
                    "rider_id"
                ] != str(rider.id)
                delivery.assigned = loop.time()
                latency["ready_to_assignment_ms"].append(
                    (delivery.assigned - delivery.ready) * 1000
                )
                counts["assigned"] += 1
                await queue.put(offer.order_id)
            await asyncio.sleep(config.poll_interval)

    async def sample() -> None:
        if sessions is not None:
            values = await invariant_sample(
                sessions, [r.id for r in actors.riders], list(deliveries)
            )
            db_max[:] = [max(a, b) for a, b in zip(db_max, values, strict=True)]
            counts["db_samples"] += 1
            async with sessions() as session:
                for key, value in (await sample_operations(session, list(deliveries))).items():
                    operation_peaks[key] = max(operation_peaks[key], value)

    async def observe() -> None:
        while True:
            await sample()
            if counts["observer_ticks"] % 5 == 0:
                print(
                    f"created={counts['created']} assigned={counts['assigned']} "
                    f"delivered={counts['delivered']}",
                    flush=True,
                )
            counts["observer_ticks"] += 1
            await asyncio.sleep(3)

    timed_out = False
    background: list[asyncio.Task[None]] = []
    try:
        async with asyncio.timeout(config.duration + config.drain), asyncio.TaskGroup() as group:
            for index, rider in enumerate(actors.riders):
                at = {k: v + rng.uniform(-0.009, 0.009) for k, v in CENTER.items()}
                movement = Movement(at, at.copy())
                queue: asyncio.Queue[UUID] = asyncio.Queue()
                fraction = index / config.riders
                background.extend(
                    (
                        group.create_task(gps(rider, movement, fraction)),
                        group.create_task(fulfill(rider, movement, queue)),
                        group.create_task(poll(rider, queue, fraction)),
                    )
                )
            background.append(group.create_task(observe()))
            for index, offset in enumerate(offsets(config.orders, config.duration)):
                await asyncio.sleep(max(0, start + offset - loop.time()))
                restaurant = rng.randrange(config.restaurants)
                destination = {
                    k: v + rng.uniform(-0.012, 0.012) for k, v in pickups[restaurant].items()
                }
                group.create_task(
                    submit(index, restaurant, destination, rng.uniform(0.8, 2.5), group)
                )
            await done.wait()
            await asyncio.sleep(max(0, end - loop.time()))
            for task in background:
                task.cancel()
    except TimeoutError:
        timed_out = True
    await sample()
    database = None
    if sessions is not None:
        async with sessions() as session:
            database = await audit(session, list(deliveries))
            counts["violations"] += sum(
                int(str(database[key]))
                for key in (
                    "assignment_and_lifecycle_mismatches",
                    "status_history_mismatches",
                    "payment_mismatches",
                    "remaining_jobs",
                    "failed_jobs",
                )
            )

    for order, delivery in list(deliveries.items())[: config.support]:
        if delivery.delivered is None:
            continue
        now = loop.time()
        response = require(
            await client.post(
                "/api/support/ask",
                headers=auth(delivery.owner),
                json={"order_id": str(order), "question": "Where is my order and what is the ETA?"},
            ),
            200,
            "Verify support",
        )
        latency["support_http_ms"].append((loop.time() - now) * 1000)
        reply = response.json()
        counts["support_verified"] += 1
        counts["support_mismatch"] += not (
            reply["grounded"]
            and reply["order_id"] == str(order)
            and reply["status"] == "DELIVERED"
            and reply["eta_seconds"] == 0
        )
        counts[f"support_{reply['response_mode']}"] += 1
    if deliveries:
        order, delivery = next(iter(deliveries.items()))
        other = next(a for a in actors.customers if a.id != delivery.owner.id)
        denied = await client.get(f"/api/orders/{order}/track", headers=auth(other))
        counts["cross_customer_denials"] += denied.status_code == 404
        counts["violations"] += denied.status_code != 404
        if delivery.delivered is not None:
            async with asyncio.timeout(15), stream(readers, delivery.owner, order, 0) as events:
                async for event in events:
                    if event.kind in {"snapshot", "reset"}:
                        ok = event.data["status"] == "DELIVERED" and event.data["location"] is None
                        counts["reconnect_verified"] += ok
                        counts["violations"] += not ok
                        break
    return {
        "configured_orders": config.orders,
        "arrival_window_seconds": config.duration,
        "riders": config.riders,
        "seed": config.seed,
        "timed_out": timed_out,
        "observed_arrival_rate": round(counts["created"] / max(0.001, latest_create - start), 2),
        "gps_rate_in_window": round(counts["gps_in_window"] / config.duration, 2),
        "assigned_in_window": sum(
            d.assigned is not None and d.assigned <= end for d in deliveries.values()
        ),
        "delivered_in_window": sum(
            d.delivered is not None and d.delivered <= end for d in deliveries.values()
        ),
        "delivered_in_drain": sum(
            d.delivered is not None and d.delivered > end for d in deliveries.values()
        ),
        "counts": dict(counts),
        "db_peak_violations": dict(
            zip(("capacity", "duplicate_assignments", "overlapping_claims"), db_max, strict=True)
        )
        if sessions is not None
        else None,
        "latency_percentiles": {k: percentiles(v) for k, v in latency.items()},
        "database": database,
        "operations_peaks": dict(operation_peaks),
        "passed": not timed_out and passed(counts, config.orders, tracked, db_max),
    }


async def main(config: Config) -> None:
    config.check_target()
    secret = os.getenv("PAYMENT_WEBHOOK_SECRET", "")
    if not secret:
        raise ValueError("Set the authorized mock payment webhook secret in the environment")
    settings = Settings.from_environment() if config.local_db else None
    if settings and (
        settings.postgres_db != "tomato_simulator_bench" or settings.postgres_host not in LOOPBACK
    ):
        raise ValueError(
            "Database observations require a dedicated local tomato_simulator_bench database"
        )
    engine = make_engine(settings) if settings else None
    sessions = async_sessionmaker(engine) if engine else None
    ids: set[UUID] = set()
    rng = Random(config.seed)
    counts: Counter[str] = Counter()

    async def observe(response: Response) -> None:
        counts["http_5xx"] += response.status_code >= 500
        counts["unexpected_429"] += response.status_code == 429

    try:
        async with (
            AsyncClient(
                base_url=config.url,
                timeout=20,
                trust_env=False,
                limits=Limits(
                    max_connections=config.concurrency, max_keepalive_connections=config.concurrency
                ),
                event_hooks={"response": [observe]},
            ) as client,
            AsyncClient(
                base_url=config.url,
                timeout=20,
                trust_env=False,
                limits=Limits(max_connections=max(1, config.tracks)),
            ) as readers,
        ):

            async def provision(
                riders: int, customers: int, near: dict[str, float]
            ) -> EvaluationResponse:
                response = require(
                    await client.post(
                        "/api/eval/actors",
                        json={
                            "riders": riders,
                            "customers": customers,
                            "restaurants": 1,
                            "near": near,
                            "rider_capacity": config.capacity,
                        },
                    ),
                    200,
                    "Provision actors",
                )
                result = EvaluationResponse.model_validate(response.json())
                ids.update(a.id for a in [*result.riders, *result.customers, *result.restaurants])
                return result

            actors = await provision(config.riders, config.customers, CENTER)
            pickups = [dict(CENTER)]
            for _ in range(1, config.restaurants):
                position = {k: v + rng.uniform(-0.006, 0.006) for k, v in CENTER.items()}
                pickups.append(position)
                actors.restaurants.extend((await provision(0, 0, position)).restaurants)
            result = await workload(
                config, client, readers, secret.encode(), actors, pickups, counts, sessions
            )
    finally:
        if engine is not None and sessions is not None:
            try:
                await remove_exercise_data(sessions, ids)
            finally:
                await engine.dispose()
    rendered = json.dumps(result, indent=2)
    print(rendered)
    if config.output:
        config.output.write_text(rendered + "\n", encoding="utf-8")
    if not result["passed"]:
        raise SystemExit(1)


def cli() -> Config:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("standard", "evaluator"), default="standard")
    parser.add_argument("--url")
    for key in (
        "riders",
        "restaurants",
        "customers",
        "orders",
        "capacity",
        "concurrency",
        "tracks",
        "support",
        "seed",
    ):
        parser.add_argument("--" + key, type=int)
    for key in ("duration", "gps_interval", "poll_interval", "drain"):
        parser.add_argument("--" + key.replace("_", "-"), type=float)
    parser.add_argument("--local-db", action="store_true")
    parser.add_argument("--allow-remote", action="store_true")
    parser.add_argument("--output", type=Path)
    values = vars(parser.parse_args())
    defaults = {"orders": 300, "duration": 120} if values.pop("mode") == "evaluator" else {}
    try:
        return Config.model_validate(
            defaults | {key: value for key, value in values.items() if value is not None}
        )
    except ValueError:
        parser.error("Invalid simulator configuration. Check argument ranges with --help.")


def failure_types(error: BaseException) -> set[str]:
    if isinstance(error, BaseExceptionGroup):
        return {name for child in error.exceptions for name in failure_types(child)}
    return {type(error).__name__}


if __name__ == "__main__":
    config = cli()
    try:
        asyncio.run(main(config))
    except (Exception, KeyboardInterrupt) as exc:
        # HTTP and validation exceptions may contain credentials or actor records.
        report = json.dumps({"passed": False, "failure_types": sorted(failure_types(exc))})
        print(report, file=sys.stderr)
        if config.output:
            config.output.write_text(report + "\n", encoding="utf-8")
        raise SystemExit(130 if isinstance(exc, KeyboardInterrupt) else 1) from None
