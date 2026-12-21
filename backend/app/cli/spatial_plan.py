"""Explain real candidate queries against a disposable spatial dataset."""

import asyncio
import json
from random import Random
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import insert, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.actors.models import Actor, ActorRole, RiderProfile
from app.core.config import Settings
from app.core.geography import geography_point
from app.db.engine import make_engine
from app.locations.candidates import nearby_rider_query
from app.locations.models import RiderLocation


def scans(node: dict[str, Any]) -> list[dict[str, Any]]:
    keys = (
        "Node Type",
        "Relation Name",
        "Index Name",
        "Plan Rows",
        "Actual Rows",
        "Actual Loops",
        "Rows Removed by Filter",
        "Rows Removed by Index Recheck",
        "Shared Hit Blocks",
        "Shared Read Blocks",
    )
    result = (
        [{key: node[key] for key in keys if key in node}] if "Scan" in node["Node Type"] else []
    )
    for child in node.get("Plans", []):
        result.extend(scans(child))
    return result


async def main() -> None:
    settings = Settings.from_environment()
    if settings.postgres_db != "tomato_location_bench" or settings.postgres_host not in {
        "127.0.0.1",
        "localhost",
        "::1",
    }:
        raise SystemExit("Set POSTGRES_DB=tomato_location_bench against a local isolated database.")
    engine = make_engine(settings)
    rng = Random(3103)
    lat, lng = 23.0225, 72.5714
    try:
        async with async_sessionmaker(engine)() as session:
            now = await session.scalar(text("SELECT clock_timestamp()"))
            stale = await session.scalar(text("SELECT clock_timestamp() - interval '90 seconds'"))
            for start in range(0, 10_000, 1000):
                actors, profiles, positions = [], [], []
                for index in range(start, start + 1000):
                    rider_id = uuid5(NAMESPACE_URL, f"tomato-spatial-benchmark/{index}")
                    spread = 0.018 if index < 6500 else 0.16
                    actors.append(
                        {
                            "id": rider_id,
                            "role": ActorRole.RIDER,
                            "is_evaluation": True,
                            "is_active": index % 11 != 0,
                        }
                    )
                    profiles.append({"actor_id": rider_id, "capacity": 2})
                    positions.append(
                        {
                            "rider_id": rider_id,
                            "revision": 1,
                            "last_seen_at": stale if index % 4 == 0 else now,
                            "position": geography_point(
                                lat=lat + rng.uniform(-spread, spread),
                                lng=lng + rng.uniform(-spread, spread),
                            ),
                        }
                    )
                await session.execute(insert(Actor), actors)
                await session.execute(insert(RiderProfile), profiles)
                await session.execute(insert(RiderLocation), positions)
            for table in ("actors", "rider_profiles", "rider_locations"):
                await session.execute(text(f"ANALYZE {table}"))
            for radius in (350, 18_000):
                query = nearby_rider_query(geography_point(lat=lat, lng=lng), radius, 30)
                sql = query.compile(dialect=engine.dialect, compile_kwargs={"literal_binds": True})
                result = await session.scalar(
                    text(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {sql}")
                )
                plan = (json.loads(result) if isinstance(result, str) else result)[0]
                print(
                    json.dumps(
                        {
                            "rows": 10_000,
                            "seed": 3103,
                            "radius_meters": radius,
                            "returned": plan["Plan"]["Actual Rows"],
                            "execution_ms": plan["Execution Time"],
                            "scans": scans(plan["Plan"]),
                        }
                    )
                )
            await session.rollback()
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
