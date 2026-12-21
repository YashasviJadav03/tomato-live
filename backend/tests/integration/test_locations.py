import asyncio
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from secrets import token_urlsafe
from typing import cast
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy import delete, event, func, literal, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.actors.models import Actor, ActorRole, RestaurantProfile, RiderProfile
from app.auth.passwords import hash_password
from app.auth.security import TokenSigner
from app.core.config import Settings
from app.core.geography import geography_point
from app.core.resources import Resources
from app.locations.candidates import find_nearby_riders, nearby_rider_query
from app.locations.models import RiderLocation
from app.main import create_app

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
    pytest.mark.skipif(
        os.environ.get("TOMATO_RUN_INTEGRATION") != "1",
        reason="requires migrated PostgreSQL/PostGIS",
    ),
]


@dataclass
class Scenario:
    client: AsyncClient
    resources: Resources
    ids: list[UUID]
    tokens: list[str]
    restaurant_id: UUID
    customer_token: str
    restaurant_token: str
    signer: TokenSigner
    cleanup: set[UUID]

    async def ping(
        self, index: int = 0, *, token: str | None = None, **changes: object
    ) -> Response:
        return await self.client.post(
            f"/api/riders/{self.ids[index]}/location",
            json={"lat": 23.0225, "lng": 72.5714, **changes},
            headers={"Authorization": f"Bearer {token or self.tokens[index]}"},
        )

    async def now(self) -> datetime:
        async with self.resources.sessions() as session:
            return cast(
                datetime, (await session.execute(select(func.clock_timestamp()))).scalar_one()
            )


@pytest_asyncio.fixture
async def api() -> AsyncIterator[Scenario]:
    secret = SecretStr(token_urlsafe(48))
    settings = Settings.from_environment().model_copy(
        update={
            "enable_eval_actors": True,
            "jwt_secret": secret,
        }
    )
    signer = TokenSigner(secret, settings.jwt_issuer, settings.jwt_audience)
    app = create_app(settings)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://tomato.test") as client,
    ):
        response = await client.post(
            "/api/eval/actors",
            json={
                "riders": 8,
                "restaurants": 1,
                "customers": 1,
                "rider_capacity": 2,
                "near": {"lat": 23.0225, "lng": 72.5714},
            },
        )
        assert response.status_code == 200
        batch = response.json()
        ids = [UUID(item["id"]) for item in batch["riders"]]
        restaurant, customer = batch["restaurants"][0], batch["customers"][0]
        cleanup = {*ids, UUID(restaurant["id"]), UUID(customer["id"])}
        resources = cast(Resources, app.state.resources)
        try:
            yield Scenario(
                client,
                resources,
                ids,
                [item["token"] for item in batch["riders"]],
                UUID(restaurant["id"]),
                customer["token"],
                restaurant["token"],
                signer,
                cleanup,
            )
        finally:
            async with resources.sessions.begin() as session:
                await session.execute(delete(Actor).where(Actor.id.in_(cleanup)))


async def test_authorization_and_missing_profile(api: Scenario) -> None:
    path = f"/api/riders/{api.ids[0]}/location"
    assert (await api.client.post(path, json={"lat": 0, "lng": 0})).status_code == 401
    assert (
        await api.ping(token=api.signer.issue(api.ids[0], ActorRole.RIDER, -5))
    ).status_code == 401
    assert (await api.ping(token=api.tokens[1])).status_code == 404
    admin_id = uuid4()
    api.cleanup.add(admin_id)
    async with api.resources.sessions.begin() as session:
        session.add(
            Actor(
                id=admin_id,
                role=ActorRole.ADMIN,
                email=f"{admin_id.hex}@example.com",
                password_hash=await hash_password(token_urlsafe(28)),
            )
        )
        inactive = await session.get_one(Actor, api.ids[1])
        inactive.is_active = False
        missing = await session.get_one(RiderProfile, api.ids[2])
        await session.delete(missing)
    for token in (
        api.restaurant_token,
        api.customer_token,
        api.signer.issue(admin_id, ActorRole.ADMIN, 10),
    ):
        assert (await api.ping(token=token)).status_code == 403
    assert (await api.ping(1)).status_code == 401
    assert (await api.ping(2)).status_code == 403


async def test_round_trip_and_mixed_timestamp_ordering(api: Scenario) -> None:
    now = await api.now()
    older = (now - timedelta(seconds=20)).isoformat()
    latest = (now - timedelta(seconds=4)).isoformat()
    first = await api.ping(lat=-24.5, lng=173.5, recorded_at=latest)
    assert first.status_code == 200, first.text
    initial = first.json()
    assert initial["accepted"] and initial["revision"] == 1
    assert datetime.fromisoformat(initial["last_seen_at"]) >= now
    for timestamp in (latest, older):
        skipped = await api.ping(recorded_at=timestamp)
        assert skipped.status_code == 200 and skipped.json() == {**initial, "accepted": False}
    for timestamp in (
        (now + timedelta(minutes=2)).isoformat(),
        (now - timedelta(minutes=2)).isoformat(),
    ):
        assert (await api.ping(recorded_at=timestamp)).status_code == 422
    assert (await api.ping(lat=True)).status_code == 422
    updated = await api.ping(lat=-30, lng=155)
    assert updated.status_code == 200 and updated.json()["revision"] == 2
    assert (await api.ping(recorded_at=older)).json() == {**updated.json(), "accepted": False}
    async with api.resources.sessions() as session:
        position, revision = (
            await session.execute(
                select(func.ST_AsText(RiderLocation.position), RiderLocation.revision).where(
                    RiderLocation.rider_id == api.ids[0]
                )
            )
        ).one()
        assert (position, revision) == ("POINT(155 -30)", 2)


async def test_exact_freshness_boundary_and_candidate_sort(api: Scenario) -> None:
    center = geography_point(lat=23.0225, lng=72.5714)
    now = await api.now()
    # Two equal-distance active riders, nearest stale/inactive, one outside, one without a ping.
    values = [
        (0, 5, 0.002),
        (1, 59.999, 0.002),
        (2, 60, 0),
        (3, 61, 0),
        (4, 5, 0),
        (5, 5, 0.1),
        (7, 5, 0.005),
    ]
    async with api.resources.sessions.begin() as session:
        inactive = await session.get_one(Actor, api.ids[4])
        inactive.is_active = False
        await session.execute(
            insert(RiderLocation),
            [
                {
                    "rider_id": api.ids[index],
                    "last_seen_at": now - timedelta(seconds=age),
                    "position": geography_point(lat=23.0225, lng=72.5714 + offset),
                    "revision": 1,
                }
                for index, age, offset in values
            ],
        )
    async with api.resources.sessions() as session:
        historical = nearby_rider_query(center, 1000, 10, reference_time=literal(now))
        expected = sorted(api.ids[:2])
        assert [row.rider_id for row in await session.execute(historical)] == [
            *expected,
            api.ids[7],
        ]
        eligible = nearby_rider_query(
            center,
            1000,
            1,
            reference_time=literal(now),
            eligibility=(RiderLocation.rider_id != expected[0],),
        )
        assert (await session.execute(eligible)).one().rider_id == expected[1]
        pickup = await session.scalar(
            select(RestaurantProfile.pickup_location).where(
                RestaurantProfile.actor_id == api.restaurant_id
            )
        )
        assert pickup is not None
        selected = await find_nearby_riders(session, pickup, 1000, 1, [api.ids[0], api.ids[1]])
        assert [r.rider_id for r in selected] == [api.ids[7]]
        boundary_distance = selected[0].distance_meters
        assert 490 < boundary_distance < 550
        assert (
            await find_nearby_riders(session, pickup, boundary_distance - 0.01, 1, api.ids[:7])
            == []
        )
        assert (await find_nearby_riders(session, pickup, boundary_distance, 1, api.ids[:7]))[
            0
        ].rider_id == api.ids[7]
        assert (await api.ping(3)).status_code == 200
        assert (await find_nearby_riders(session, pickup, 1000, 1))[0].rider_id == api.ids[3]


async def test_ignored_device_ping_does_not_reactivate_stale_rider(api: Scenario) -> None:
    now = await api.now()
    recorded = now - timedelta(seconds=5)
    assert (await api.ping(recorded_at=recorded.isoformat())).status_code == 200
    async with api.resources.sessions.begin() as session:
        await session.execute(
            update(RiderLocation)
            .where(RiderLocation.rider_id == api.ids[0])
            .values(last_seen_at=now - timedelta(seconds=61))
        )
    duplicate = await api.ping(recorded_at=recorded.isoformat())
    assert duplicate.status_code == 200 and not duplicate.json()["accepted"]
    async with api.resources.sessions() as session:
        assert not await find_nearby_riders(session, geography_point(lat=23, lng=72), 100000, 10)
        assert (await api.ping()).json()["revision"] == 2
        assert await find_nearby_riders(session, geography_point(lat=23, lng=72), 100000, 10)


async def blocked_pings(api: Scenario, sql: str, bodies: list[dict[str, object]]) -> list[Response]:
    async with asyncio.timeout(20), asyncio.TaskGroup() as group:
        async with api.resources.sessions.begin() as locker, api.resources.sessions() as monitor:
            await locker.execute(text(sql), {"id": api.ids[0]})
            blocker = await locker.scalar(select(func.pg_backend_pid()))
            await monitor.connection()
            tasks = [group.create_task(api.ping(0, token=None, **body)) for body in bodies]
            while True:
                await monitor.execute(select(func.pg_stat_clear_snapshot()))
                queued = await monitor.scalar(
                    text(
                        "WITH RECURSIVE waiting(pid) AS (SELECT CAST(:blocker AS int) UNION "
                        "SELECT a.pid FROM pg_stat_activity a JOIN waiting "
                        "ON waiting.pid=ANY(pg_blocking_pids(a.pid))) "
                        "SELECT count(*)-1 FROM waiting"
                    ),
                    {"blocker": blocker},
                )
                if queued is not None and queued >= 2:
                    break
                await asyncio.sleep(0.01)
    return [task.result() for task in tasks]


async def test_concurrent_first_pings_and_timestamp_contention(api: Scenario) -> None:
    pings = await blocked_pings(
        api,
        "SELECT actor_id FROM rider_profiles WHERE actor_id=:id FOR UPDATE",
        [{"lat": float(i)} for i in range(12)],
    )
    assert all(response.status_code == 200 for response in pings)
    assert sorted(response.json()["revision"] for response in pings) == list(range(1, 13))
    ordered = sorted((response.json() for response in pings), key=lambda item: item["revision"])
    assert [item["last_seen_at"] for item in ordered] == sorted(
        item["last_seen_at"] for item in ordered
    )
    now = await api.now()
    result = await blocked_pings(
        api,
        "SELECT rider_id FROM rider_locations WHERE rider_id=:id FOR UPDATE",
        [
            {"lat": 22 + i / 10, "recorded_at": (now - timedelta(seconds=i)).isoformat()}
            for i in range(1, 7)
        ],
    )
    assert all(response.status_code == 200 for response in result)
    assert result[0].json()["accepted"]
    async with api.resources.sessions() as session:
        latest, revision, position = (
            await session.execute(
                select(
                    RiderLocation.device_recorded_at,
                    RiderLocation.revision,
                    func.ST_AsText(RiderLocation.position),
                ).where(RiderLocation.rider_id == api.ids[0])
            )
        ).one()
        assert latest == now - timedelta(seconds=1)
        assert revision == 12 + sum(response.json()["accepted"] for response in result)
        assert position == "POINT(72.5714 22.1)"


async def test_failed_commit_rolls_back_position(api: Scenario) -> None:
    first = await api.ping()
    assert first.status_code == 200

    def fail_commit(session: Session) -> None:
        raise RuntimeError("Controlled location commit failure")

    event.listen(Session, "before_commit", fail_commit)
    try:
        assert (await api.ping(lat=-10)).status_code == 500
    finally:
        event.remove(Session, "before_commit", fail_commit)
    async with api.resources.sessions() as session:
        result = await session.get_one(RiderLocation, api.ids[0])
        assert result.revision == 1 and result.last_seen_at == datetime.fromisoformat(
            first.json()["last_seen_at"]
        )


async def test_candidate_snapshot_changes_only_after_commit(api: Scenario) -> None:
    assert (await api.ping()).status_code == 200
    point = geography_point(lat=23.0225, lng=72.5714)
    async with api.resources.sessions() as reader:
        async with api.resources.sessions.begin() as writer:
            await writer.execute(
                update(RiderLocation)
                .where(RiderLocation.rider_id == api.ids[0])
                .values(last_seen_at=func.clock_timestamp() - text("interval '61 seconds'"))
            )
            assert (await find_nearby_riders(reader, point, 500, 1))[0].rider_id == api.ids[0]
        assert await find_nearby_riders(reader, point, 500, 1) == []


async def test_database_rejects_location_without_rider_profile(api: Scenario) -> None:
    with pytest.raises(IntegrityError):
        async with api.resources.sessions.begin() as session:
            await session.execute(
                insert(RiderLocation).values(
                    rider_id=api.restaurant_id,
                    position=geography_point(lat=0, lng=0),
                    last_seen_at=func.clock_timestamp(),
                    revision=1,
                )
            )
