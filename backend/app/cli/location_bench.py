"""Local authenticated ping benchmark and controlled spatial smoke."""

import asyncio
import json
import os
from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import timedelta
from math import ceil
from random import Random
from time import perf_counter
from uuid import UUID

from httpx import AsyncClient, HTTPError, Limits
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.actors.models import Actor, RestaurantProfile
from app.core.config import Settings
from app.db.engine import make_engine
from app.locations.candidates import find_nearby_riders
from app.locations.models import RiderLocation


@dataclass(frozen=True)
class Sample:
    status: int
    elapsed_ms: float
    accepted: bool
    revision: int


def summarize(label: str, samples: list[Sample], seconds: float, rows: int) -> None:
    values = sorted(sample.elapsed_ms for sample in samples)
    pct = {f"p{p}_ms": round(values[ceil(len(values) * p / 100) - 1], 2) for p in (50, 95, 99)}
    print(
        json.dumps(
            {
                "scenario": label,
                "requests": len(samples),
                "elapsed_seconds": round(seconds, 3),
                "requests_per_second": round(len(samples) / seconds, 2),
                "http_200": sum(s.status == 200 for s in samples),
                "ignored": sum(s.status == 200 and not s.accepted for s in samples),
                "unexpected_failures": sum(s.status != 200 for s in samples),
                "server_errors": sum(s.status >= 500 for s in samples),
                "unique_rows": rows,
                **pct,
            }
        )
    )
    if any(sample.status != 200 for sample in samples):
        raise RuntimeError("Unexpected location response")


async def main() -> None:
    settings = Settings.from_environment()
    if settings.postgres_host not in {"localhost", "127.0.0.1", "::1"}:
        raise SystemExit("The benchmark requires a local database.")
    center = {"lat": 23.0225, "lng": 72.5714}
    engine = make_engine(settings)
    sessions = async_sessionmaker(engine)
    cleanup: set[UUID] = set()
    try:
        async with AsyncClient(
            base_url=f"http://127.0.0.1:{int(os.environ.get('API_PORT', '8000'))}",
            limits=Limits(max_connections=110, max_keepalive_connections=110),
            timeout=30,
            trust_env=False,
        ) as client:
            batch = await client.post(
                "/api/eval/actors",
                json={
                    "riders": 106,
                    "restaurants": 1,
                    "customers": 0,
                    "near": center,
                    "rider_capacity": 2,
                },
            )
            if batch.status_code != 200:
                raise RuntimeError(f"Evaluation provisioning returned HTTP {batch.status_code}")
            riders = batch.json()["riders"]
            ids = [UUID(rider["id"]) for rider in riders]
            restaurant_id = UUID(batch.json()["restaurants"][0]["id"])
            cleanup.update([*ids, restaurant_id])

            async def ping(index: int, **point: object) -> Sample:
                rider = riders[index]
                started = perf_counter()
                try:
                    result = await client.post(
                        f"/api/riders/{rider['id']}/location",
                        json={**center, **point},
                        headers={"Authorization": f"Bearer {rider['token']}"},
                    )
                except HTTPError:
                    return Sample(0, (perf_counter() - started) * 1000, False, 0)
                data = result.json() if result.status_code == 200 else {}
                return Sample(
                    result.status_code,
                    (perf_counter() - started) * 1000,
                    data.get("accepted", False),
                    data.get("revision", 0),
                )

            async def check_rows(expected: int) -> int:
                async with sessions() as session:
                    count = await session.scalar(
                        select(func.count())
                        .select_from(RiderLocation)
                        .where(RiderLocation.rider_id.in_(ids[:100]))
                    )
                if count != expected:
                    raise RuntimeError(f"Expected {expected} rider rows, found {count}")
                return expected

            rng = Random(3103)
            start = perf_counter()
            scheduled: list[asyncio.Task[Sample]] = []
            for index in range(600):
                await asyncio.sleep(max(0, start + index / 20 - perf_counter()))
                offset = rng.uniform(-0.01, 0.01)
                scheduled.append(asyncio.create_task(ping(index % 100, lat=center["lat"] + offset)))
            sustained = await asyncio.gather(*scheduled)
            await asyncio.sleep(max(0, start + 30 - perf_counter()))
            summarize(
                "600 staggered pings over 30 seconds",
                sustained,
                perf_counter() - start,
                await check_rows(100),
            )
            if not all(sample.accepted for sample in sustained):
                raise RuntimeError("Untimestamped movement should be accepted")

            async def burst(label: str, calls: list[Awaitable[Sample]]) -> list[Sample]:
                start = perf_counter()
                samples = await asyncio.gather(*calls)
                summarize(label, samples, perf_counter() - start, await check_rows(100))
                return samples

            independent = await burst(
                "100 concurrent independent riders", [ping(i) for i in range(100)]
            )
            if any(not sample.accepted or sample.revision != 7 for sample in independent):
                raise RuntimeError("Independent rider revisions must be seven")
            async with sessions() as session:
                now = (await session.execute(select(func.clock_timestamp()))).scalar_one()
            contended = await burst(
                "12 concurrent observations for one rider",
                [
                    ping(
                        0,
                        lng=center["lng"] + index / 1000,
                        recorded_at=(now - timedelta(seconds=index)).isoformat(),
                    )
                    for index in range(1, 13)
                ],
            )
            async with sessions() as session:
                record = await session.get_one(RiderLocation, ids[0])
                lng = await session.scalar(
                    select(
                        func.ST_X(func.ST_GeomFromEWKB(func.ST_AsBinary(RiderLocation.position)))
                    ).where(RiderLocation.rider_id == ids[0])
                )
                if (
                    record.device_recorded_at != now - timedelta(seconds=1)
                    or record.revision != 7 + sum(sample.accepted for sample in contended)
                    or lng is None
                    or abs(lng - (center["lng"] + 0.001)) > 1e-9
                ):
                    raise RuntimeError("Unexpected same-rider contention outcome")

            for index, offset in [(100, 0.001), (101, 0.003), (102, 0), (103, 0.1), (105, 0)]:
                if not (await ping(index, lng=center["lng"] + offset)).accepted:
                    raise RuntimeError("Controlled smoke ping failed")
            async with sessions.begin() as session:
                await session.execute(
                    update(RiderLocation)
                    .where(RiderLocation.rider_id == ids[102])
                    .values(last_seen_at=now - timedelta(seconds=61))
                )
            exclusions = [*ids[:100], ids[105]]
            async with sessions() as session:
                pickup = await session.scalar(
                    select(RestaurantProfile.pickup_location).where(
                        RestaurantProfile.actor_id == restaurant_id
                    )
                )
                assert pickup is not None
                before = await find_nearby_riders(session, pickup, 800, 10, exclusions)
                assert [row.rider_id for row in before] == [ids[100], ids[101]]
                assert (await ping(101)).accepted
                moved = await find_nearby_riders(session, pickup, 800, 10, exclusions)
                assert [row.rider_id for row in moved] == [ids[101], ids[100]]
                assert (await ping(102, lng=center["lng"] + 0.0001)).accepted
                reconnected = await find_nearby_riders(session, pickup, 800, 10, exclusions)
                assert [row.rider_id for row in reconnected] == [ids[101], ids[102], ids[100]]
                print(
                    json.dumps(
                        {
                            "smoke": "ordered, moved, and reconnected",
                            "initial_distances_m": [
                                round(row.distance_meters, 2) for row in before
                            ],
                            "final_distances_m": [
                                round(row.distance_meters, 2) for row in reconnected
                            ],
                        }
                    )
                )
    finally:
        try:
            if cleanup:
                async with sessions.begin() as session:
                    await session.execute(delete(Actor).where(Actor.id.in_(cleanup)))
        finally:
            await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
