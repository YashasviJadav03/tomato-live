import asyncio
import os
import socket
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from io import StringIO
from secrets import token_urlsafe
from time import time
from typing import cast
from uuid import UUID, uuid4

import jwt
import pytest
import pytest_asyncio
import uvicorn
from httpx import AsyncClient
from pydantic import SecretStr
from redis.exceptions import RedisError
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.pool import QueuePool

from app.actors.models import Actor, ActorRole
from app.auth.passwords import hash_password
from app.auth.security import JWT_ALGORITHM, TokenSigner
from app.cli.dispatch_http import (
    CENTER,
    auth,
    go_ready,
    list_offers,
    pay,
    ping,
    place,
    restaurant_accept,
    send_acceptance,
    set_rider_status,
)
from app.cli.exercise_data import remove_exercise_data
from app.cli.tracking_http import Event, matching, read_sse
from app.core.config import Settings
from app.core.logging import application_logger
from app.core.resources import Resources, make_redis
from app.dispatch.queue import claim_jobs
from app.dispatch.service import process_claim
from app.evaluation.schemas import EvaluationResponse, IssuedActor
from app.locations.models import RiderLocation
from app.main import create_app
from app.orders.models import DispatchJob, OrderEvent
from app.orders.policy import OrderStatus
from app.realtime.hub import Hub
from app.realtime.notifications import Notification, publish
from app.realtime.publisher import publish_batch, publisher_loop
from app.tracking import router as tracking_router
from app.tracking.service import read_update

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
    pytest.mark.skipif(
        os.environ.get("TOMATO_RUN_INTEGRATION") != "1",
        reason="requires PostgreSQL/PostGIS and Redis",
    ),
]


class NetworkServer(uvicorn.Server):
    @contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


@dataclass(frozen=True)
class Server:
    client: AsyncClient
    resources: Resources
    hub: Hub
    log: StringIO


async def wait_until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(8):
        while True:
            if condition():
                return
            await asyncio.sleep(0.01)


@asynccontextmanager
async def network(settings: Settings) -> AsyncIterator[Server]:
    log = StringIO()
    app = create_app(settings, logger=application_logger(log))
    server = NetworkServer(
        uvicorn.Config(
            app,
            access_log=False,
            proxy_headers=False,
            log_config=None,
            timeout_graceful_shutdown=2,
            ws="none",
        )
    )
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        async with asyncio.TaskGroup() as group:
            group.create_task(server.serve(sockets=[listener]))
            try:
                await wait_until(lambda: server.started)
                async with AsyncClient(
                    base_url=f"http://127.0.0.1:{port}", timeout=8, trust_env=False
                ) as client:
                    yield Server(client, app.state.resources, app.state.tracking_hub, log)
            finally:
                server.should_exit = True


@dataclass(frozen=True)
class Scenario:
    server: Server
    settings: Settings
    actors: EvaluationResponse
    secret: bytes

    async def place(self, customer: IssuedActor | None = None) -> UUID:
        return await place(
            self.server.client, customer or self.actors.customers[0], self.actors.restaurants[0]
        )

    async def ready(self, order: UUID) -> None:
        client = self.server.client
        await pay(client, order, self.secret)
        await restaurant_accept(client, self.actors.restaurants[0], order)
        await go_ready(client, self.actors.restaurants[0], order)

    async def publish(self) -> int:
        return await publish_batch(
            self.server.resources.sessions, self.server.resources.redis, self.settings
        )

    async def assign(self, order: UUID, rider: IssuedActor) -> None:
        async with self.server.resources.sessions.begin() as session:
            await session.execute(
                update(DispatchJob)
                .where(DispatchJob.order_id == order)
                .values(run_after=func.clock_timestamp())
            )
        (claim,) = await claim_jobs(self.server.resources.sessions, "tracking-test", 1, 20)
        assert claim.order_id == order
        result = await process_claim(self.server.resources.sessions, claim, self.settings)
        assert result.outcome == "offer_created"
        offers = await list_offers(self.server.client, rider)
        offer = next(data for data in offers if data.order_id == order)
        assert (await send_acceptance(self.server.client, rider, offer.offer_id)).status_code == 200


@pytest_asyncio.fixture
async def scenario() -> AsyncIterator[Scenario]:
    secret = token_urlsafe(40)
    settings = Settings.from_environment().model_copy(
        update={
            "jwt_secret": SecretStr(token_urlsafe(40)),
            "payment_webhook_secret": SecretStr(secret),
            "enable_eval_actors": True,
            "support_provider": "disabled",
            "tracking_reconcile_seconds": 0.5,
            "tracking_heartbeat_seconds": 0.25,
            "tracking_replay_limit": 16,
            "cors_origins": ("http://localhost:5173",),
        }
    )
    async with network(settings) as server:
        await asyncio.wait_for(server.hub.listening.wait(), 5)
        response = await server.client.post(
            "/api/eval/actors",
            json={
                "riders": 2,
                "restaurants": 1,
                "customers": 2,
                "near": CENTER,
                "rider_capacity": 2,
            },
        )
        assert response.status_code == 200
        actors = EvaluationResponse.model_validate(response.json())
        ids = {actor.id for actor in [*actors.riders, *actors.customers, *actors.restaurants]}
        try:
            yield Scenario(server, settings, actors, secret.encode())
        finally:
            await remove_exercise_data(server.resources.sessions, ids)


@asynccontextmanager
async def track(
    client: AsyncClient, owner: IssuedActor, order: UUID, cursor: int | None = None
) -> AsyncIterator[AsyncIterator[Event]]:
    headers = auth(owner)
    if cursor is not None:
        headers["Last-Event-ID"] = str(cursor)
    async with client.stream("GET", f"/api/orders/{order}/track", headers=headers) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["x-accel-buffering"] == "no"
        assert "no-cache" in response.headers["cache-control"]
        yield read_sse(response)


def is_kind(kind: str) -> Callable[[Event], bool]:
    return lambda event: event.kind == kind


async def test_customer_privacy_terminal_and_heartbeat(scenario: Scenario) -> None:
    owner, other = scenario.actors.customers
    rider = scenario.actors.riders[0]
    client = scenario.server.client
    order = await scenario.place()
    route = f"/api/orders/{order}/track"
    preflight = await client.options(
        route,
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "Authorization, Last-Event-ID",
        },
    )
    assert preflight.status_code == 200
    signer = TokenSigner(
        cast(SecretStr, scenario.settings.jwt_secret),
        scenario.settings.jwt_issuer,
        scenario.settings.jwt_audience,
    )
    admin = uuid4()
    password_hash = await hash_password(token_urlsafe(24))
    async with scenario.server.resources.sessions.begin() as session:
        await session.execute(
            insert(Actor).values(
                id=admin,
                role=ActorRole.ADMIN,
                email=f"{admin}@example.invalid",
                password_hash=password_hash,
            )
        )
    try:
        blocked = await client.get(
            route, headers={"Authorization": f"Bearer {signer.issue(admin, ActorRole.ADMIN, 1)}"}
        )
        assert blocked.status_code == 403
    finally:
        async with scenario.server.resources.sessions.begin() as session:
            await session.execute(delete(Actor).where(Actor.id == admin))
    for path, headers, status in (
        (route, {}, 401),
        (route, {"Authorization": "Bearer invalid"}, 401),
        (route, auth(other), 404),
        (route, auth(rider), 403),
        (route, auth(scenario.actors.restaurants[0]), 403),
        (route, {"Authorization": f"Bearer {signer.issue(owner.id, ActorRole.ADMIN, 1)}"}, 401),
        (f"/api/orders/{uuid4()}/track", auth(owner), 404),
        (route, {**auth(owner), "Last-Event-ID": "-1"}, 422),
    ):
        result = await client.get(path, headers=headers)
        assert result.status_code == status
        assert result.json()["error"]["request_id"]
    async with track(client, owner, order) as events:
        first = await anext(events)
        assert first.kind == "snapshot" and first.version == 1
        assert first.data["status"] == "PLACED" and first.data["location"] is None
        assert first.data["rider_id"] is None and first.data["eta_seconds"] is None
        assert (await matching(events, is_kind("heartbeat"))).version is None
        pool = cast(QueuePool, scenario.server.resources.engine.sync_engine.pool)
        await wait_until(lambda: pool.checkedout() == 0)
        result = await client.post(
            f"/api/orders/{order}/status", headers=auth(owner), json={"status": "CANCELLED"}
        )
        assert result.status_code == 200
        await scenario.publish()
        terminal = await matching(
            events, lambda e: e.kind == "snapshot" and e.data["status"] == "CANCELLED"
        )
        assert terminal.data["eta_seconds"] is None and terminal.data["location"] is None
        with pytest.raises(StopAsyncIteration):
            await anext(events)
    await wait_until(lambda: scenario.server.hub.active_count == 0)


async def test_tracking_limit_preserves_order_privacy(scenario: Scenario) -> None:
    owner, other = scenario.actors.customers
    order = await scenario.place()
    settings = scenario.settings.model_copy(update={"tracking_max_streams": 1})
    async with network(settings) as peer, track(peer.client, owner, order) as events:
        assert (await anext(events)).kind == "snapshot"
        route = f"/api/orders/{order}/track"
        assert (await peer.client.get(route, headers=auth(other))).status_code == 404
        limited = await peer.client.get(route, headers=auth(owner))
        assert limited.status_code == 503
        assert limited.json()["error"]["code"] == "TRACKING_CAPACITY"
        assert peer.hub.active_count == 1


async def test_multi_instance_shared_rider_replay_and_offline(scenario: Scenario) -> None:
    api = scenario.server
    owner, other = scenario.actors.customers
    rider, unrelated = scenario.actors.riders
    first, second, unassigned = (
        await scenario.place(),
        await scenario.place(other),
        await scenario.place(),
    )
    await ping(api.client, rider, 0.015)
    peer_settings = scenario.settings.model_copy(update={"tracking_reconcile_seconds": 30})
    async with network(peer_settings) as peer, AsyncExitStack() as stack:
        await asyncio.wait_for(peer.hub.listening.wait(), 5)
        a = await stack.enter_async_context(track(api.client, owner, first))
        b = await stack.enter_async_context(track(peer.client, other, second))
        c = await stack.enter_async_context(track(peer.client, owner, unassigned))
        assert (await anext(a)).version == (await anext(b)).version == (await anext(c)).version == 1
        for order in (first, second):
            await scenario.ready(order)
            await scenario.assign(order, rider)
        await scenario.publish()
        base = []
        for stream in (a, b):
            (await matching(stream, is_kind("assignment")))
            base.append(
                await matching(
                    stream, lambda e: e.kind == "snapshot" and e.data["rider_id"] == str(rider.id)
                )
            )
        stamp = datetime.now(UTC)
        ping_url = f"/api/riders/{rider.id}/location"
        moved = await api.client.post(
            ping_url,
            headers=auth(rider),
            json={
                **CENTER,
                "lng": CENTER["lng"] + 0.001,
                "recorded_at": stamp.isoformat(),
            },
        )
        assert moved.status_code == 200 and moved.json()["accepted"]
        revision = moved.json()["revision"]
        for before, stream in zip(base, (a, b), strict=True):
            latest = await matching(stream, is_kind("location"))
            assert latest.version is None and latest.data["location_revision"] == revision
            assert latest.data["eta_seconds"] < before.data["eta_seconds"]
        async with api.resources.redis.pubsub() as witness:
            await witness.subscribe(api.hub.channel)
            acknowledgement = await witness.get_message(timeout=2)
            assert acknowledgement is not None and acknowledgement["type"] == "subscribe"
            ignored = await api.client.post(
                ping_url,
                headers=auth(rider),
                json={
                    **CENTER,
                    "recorded_at": (stamp - timedelta(seconds=1)).isoformat(),
                },
            )
            marker = Notification(kind="order", entity_id=uuid4(), revision=1)
            await publish(api.resources.redis, api.hub.channel, [marker], 1)
            notice = await witness.get_message(timeout=2)
            assert notice is not None
            assert Notification.model_validate_json(notice["data"]) == marker
        assert ignored.status_code == 200 and ignored.json()["accepted"] is False
        assert ignored.json()["revision"] == revision
        await ping(api.client, unrelated, 0.04)
        assert (await anext(c)).kind == "heartbeat"
        for stream in (a, b):
            assert (await anext(stream)).kind == "heartbeat"
        async with api.resources.sessions.begin() as session:
            await session.execute(
                update(RiderLocation)
                .where(RiderLocation.rider_id == rider.id)
                .values(
                    last_seen_at=func.clock_timestamp() - text("interval '61 seconds'"),
                    device_recorded_at=None,
                )
            )
        offline = await matching(a, is_kind("availability"))
        assert offline.data["rider_online"] is False and offline.data["location"] is None
        assert offline.data["eta_seconds"] is None
        await ping(peer.client, rider, 0.002)
        online = await matching(a, is_kind("availability"))
        assert online.data["rider_online"] and online.data["location_revision"] > revision

    await set_rider_status(api.client, rider, first, OrderStatus.PICKED_UP)
    await ping(api.client, rider, 0.003)
    await scenario.publish()
    async with track(api.client, owner, first, 1) as replay:
        history = [await anext(replay) for _ in range(4)]
        assert [e.data["status"] for e in history] == ["ACCEPTED", "READY", "READY", "PICKED_UP"]
        assert [e.kind for e in history] == ["status", "status", "assignment", "status"]
        assert [e.version for e in history] == sorted(cast(int, e.version) for e in history)
        latest = await anext(replay)
        assert latest.kind == "snapshot" and latest.data["location_revision"] > revision
        await set_rider_status(api.client, rider, first, OrderStatus.DELIVERED)
        await scenario.publish()
        terminal = await matching(
            replay, lambda e: e.kind == "snapshot" and e.data["status"] == "DELIVERED"
        )
        assert terminal.data["eta_seconds"] == 0 and terminal.data["rider_id"] is None
        assert terminal.data["location"] is None
        await ping(api.client, rider, 0.004)
        with pytest.raises(StopAsyncIteration):
            await anext(replay)


async def test_outbox_commit_rollback_retry_duplicate_and_concurrent(scenario: Scenario) -> None:
    order = await scenario.place()
    sessions = scenario.server.resources.sessions
    redis = scenario.server.resources.redis
    async with redis.pubsub() as subscriber:
        await subscriber.subscribe(scenario.server.hub.channel)
        ack = await subscriber.get_message(timeout=2)
        assert ack is not None and ack["type"] == "subscribe"
        with pytest.raises(RuntimeError):
            async with sessions.begin() as session:
                session.add(
                    OrderEvent(
                        order_id=order,
                        version=999,
                        event_type="order.placed",
                        payload={"status": "PLACED"},
                        occurred_at=datetime.now(UTC),
                    )
                )
                await session.flush()
                assert await scenario.publish() == 1
                raise RuntimeError("rollback fixture")
        notice = await subscriber.get_message(timeout=2)
        assert notice is not None
        assert Notification.model_validate_json(notice["data"]).revision == 1
        async with sessions() as session:
            rows = (
                await session.scalars(select(OrderEvent).where(OrderEvent.order_id == order))
            ).all()
            assert [entry.version for entry in rows] == [1] and rows[0].published_at is not None
    await scenario.ready(order)
    with socket.socket() as closed_socket:
        closed_socket.bind(("127.0.0.1", 0))
        broken = make_redis(
            scenario.settings.model_copy(update={"redis_port": closed_socket.getsockname()[1]})
        )
        try:
            with pytest.raises((RedisError, TimeoutError)):
                await publish_batch(sessions, broken, scenario.settings)
        finally:
            await broken.aclose()
    async with sessions() as session:
        pending = (
            await session.scalars(
                select(OrderEvent.version).where(
                    OrderEvent.order_id == order, OrderEvent.published_at.is_(None)
                )
            )
        ).all()
        assert len(pending) == 3
    configuration = scenario.settings.model_copy(update={"outbox_batch_size": 1})
    result = await asyncio.gather(
        *(publish_batch(sessions, redis, configuration) for _ in range(4))
    )
    assert sum(result) == 3
    async with track(scenario.server.client, scenario.actors.customers[0], order, 1) as events:
        assert (await anext(events)).data["status"] == "ACCEPTED"
        assert (await anext(events)).data["status"] == "READY"
        assert (await anext(events)).kind == "snapshot"
        duplicate = Notification(kind="order", entity_id=order, revision=4)
        await publish(redis, scenario.server.hub.channel, [duplicate, duplicate], 1)
        assert (await anext(events)).kind == "heartbeat"


async def test_publisher_loop_restart_drains_its_backlog(scenario: Scenario) -> None:
    order = await scenario.place()
    sessions = scenario.server.resources.sessions
    settings = scenario.settings.model_copy(update={"outbox_idle_seconds": 0.05})
    log = StringIO()
    logger = application_logger(log)
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        broken = make_redis(settings.model_copy(update={"redis_port": reserved.getsockname()[1]}))
        try:
            stop = asyncio.Event()
            async with asyncio.TaskGroup() as group:
                group.create_task(publisher_loop(sessions, broken, settings, stop, logger))
                try:
                    await wait_until(lambda: "outbox_publish_retry" in log.getvalue())
                finally:
                    stop.set()
        finally:
            await broken.aclose()
    statement = select(OrderEvent.published_at).where(OrderEvent.order_id == order)
    async with sessions() as session:
        assert await session.scalar(statement) is None

    stop = asyncio.Event()
    async with asyncio.TaskGroup() as group:
        group.create_task(
            publisher_loop(sessions, scenario.server.resources.redis, settings, stop, logger)
        )
        try:
            async with asyncio.timeout(5):
                while True:
                    async with sessions() as session:
                        if await session.scalar(statement) is not None:
                            break
                    await asyncio.sleep(0.02)
        finally:
            stop.set()


async def test_initial_read_race_and_cursor_reset(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = scenario.server
    owner = scenario.actors.customers[0]
    order = await scenario.place()
    snapshot_read, proceed = asyncio.Event(), asyncio.Event()

    async def delayed(*args: object, **kwargs: object) -> object:
        # Wrap only the selected initial read and release it after a new commit.
        result = await read_update(
            api.resources.sessions, scenario.settings, order, owner.id, cast(int | None, args[-1])
        )
        if not snapshot_read.is_set():
            snapshot_read.set()
            await proceed.wait()
        return result

    async def consume() -> None:
        async with track(api.client, owner, order) as events:
            assert (await anext(events)).data["status"] == "PLACED"
            assert (await matching(events, is_kind("status"))).data["status"] == "ACCEPTED"

    with monkeypatch.context() as patch:
        patch.setattr(tracking_router, "read_update", delayed)
        async with asyncio.TaskGroup() as group:
            group.create_task(consume())
            await asyncio.wait_for(snapshot_read.wait(), 5)
            await scenario.ready(order)
            await scenario.publish()
            proceed.set()
    async with track(api.client, owner, order, 99) as events:
        assert (await anext(events)).kind == "reset"
    limited = scenario.settings.model_copy(update={"tracking_replay_limit": 1})
    async with network(limited) as peer, track(peer.client, owner, order, 0) as events:
        assert (await anext(events)).kind == "reset"


async def test_expiry_deactivation_and_reconciliation_without_redis(scenario: Scenario) -> None:
    api = scenario.server
    owner = scenario.actors.customers[0]
    rider = scenario.actors.riders[0]
    order = await scenario.place()
    with socket.socket() as closed_socket:
        closed_socket.bind(("127.0.0.1", 0))
        settings = scenario.settings.model_copy(
            update={"redis_port": closed_socket.getsockname()[1]}
        )
        async with network(settings) as peer:
            blocked = await peer.client.post(
                "/api/eval/actors",
                json={
                    "riders": 1,
                    "restaurants": 1,
                    "customers": 1,
                    "near": CENTER,
                    "rider_capacity": 1,
                },
            )
            assert blocked.status_code == 503 and blocked.headers["Retry-After"]
            await ping(api.client, rider, 0.01)
            await scenario.ready(order)
            await scenario.assign(order, rider)
            async with track(peer.client, owner, order, 1) as events:
                latest = await matching(events, is_kind("snapshot"))
                assert latest.data["rider_id"] == str(rider.id)
                await ping(peer.client, rider, 0.002)
                location = await matching(events, is_kind("location"))
                assert location.data["location_revision"] > latest.data["location_revision"]
                await wait_until(lambda: "location_notification_failed" in peer.log.getvalue())
                async with api.resources.sessions.begin() as session:
                    await session.execute(
                        update(Actor).where(Actor.id == owner.id).values(is_active=False)
                    )
                async with asyncio.timeout(4):
                    with pytest.raises(StopAsyncIteration):
                        await anext_until_closed(events)
            async with api.resources.sessions.begin() as session:
                await session.execute(
                    update(Actor).where(Actor.id == owner.id).values(is_active=True)
                )
    secret = cast(SecretStr, scenario.settings.jwt_secret)
    signer = TokenSigner(secret, scenario.settings.jwt_issuer, scenario.settings.jwt_audience)
    claims = signer.verify(owner.token).model_copy(update={"exp": int(time()) + 2})
    token = jwt.encode(
        claims.model_dump(mode="json"), secret.get_secret_value(), algorithm=JWT_ALGORITHM
    )
    async with track(api.client, owner.model_copy(update={"token": token}), order) as events:
        assert (await anext(events)).kind == "snapshot"
        async with asyncio.timeout(4):
            with pytest.raises(StopAsyncIteration):
                await anext_until_closed(events)


async def anext_until_closed(events: AsyncIterator[Event]) -> None:
    while True:
        await anext(events)


@pytest.mark.parametrize("compatible", [True, False])
async def test_bonus_batching_http_and_private_eta(scenario: Scenario, compatible: bool) -> None:
    client = scenario.server.client
    rider = scenario.actors.riders[0]
    first_owner, second_owner = scenario.actors.customers
    restaurant = scenario.actors.restaurants[0]
    orders = []
    for owner, offset in ((first_owner, 0.02), (second_owner, 0.021 if compatible else -0.021)):
        created = await client.post(
            "/api/orders",
            headers={**auth(owner), "Idempotency-Key": uuid4().hex},
            json={
                "restaurant_id": str(restaurant.id),
                "delivery_location": {**CENTER, "lng": CENTER["lng"] + offset},
                "total": 100,
            },
        )
        assert created.status_code == 201
        orders.append(UUID(created.json()["id"]))
    first, second = orders
    await ping(client, rider, 0)
    await scenario.ready(first)
    await scenario.assign(first, rider)
    route_path = f"/api/riders/{rider.id}/route"
    one = (await client.get(route_path, headers=auth(rider))).json()
    assert one["active_assignment_count"] == 1
    async with track(client, first_owner, first) as events:
        initial = await anext(events)
        await scenario.ready(second)
        (claim,) = await claim_jobs(scenario.server.resources.sessions, "bonus-batch", 1, 20)
        assert claim.order_id == second
        assert (
            await process_claim(scenario.server.resources.sessions, claim, scenario.settings)
        ).outcome == "offer_created"
        pending = (await client.get(route_path, headers=auth(rider))).json()
        assert pending["active_assignment_count"] == 1
        offer = next(item for item in await list_offers(client, rider) if item.order_id == second)
        assert (await send_acceptance(client, rider, offer.offer_id)).status_code == 200
        response = await client.get(route_path, headers=auth(rider))
        assert response.status_code == 200
        route = response.json()
        assert route["active_assignment_count"] == 2
        sequence = [
            (stop["kind"], "A" if stop["order_id"] == str(first) else "B")
            for stop in route["stops"]
        ]
        for label in ("A", "B"):
            assert sequence.index(("PICKUP", label)) < sequence.index(("DROPOFF", label))
        baseline = route["baseline_distance_meters"]
        saved = route["distance_saved_meters"]
        print(
            "HTTP route",
            route["classification"],
            sequence,
            {
                "baseline_m": round(baseline, 2),
                "planned_m": round(route["total_distance_meters"], 2),
                "saved_m": round(saved, 2),
                "saved_percent": round(100 * saved / baseline, 2),
                "delay_a_s": route["additional_delay_seconds"][str(first)],
                "eta_a_s": route["eta_seconds"][str(first)],
            },
        )
        if not compatible:
            assert route["classification"] == "SEQUENTIAL" and saved == 0
            return
        assert route["classification"] == "BATCHED"
        assert route["distance_saved_meters"] > 0
        assert route["additional_delay_seconds"][str(first)] <= 180
        assert (await client.get(route_path, headers=auth(first_owner))).status_code == 403
        assert (
            await client.get(route_path, headers=auth(scenario.actors.riders[1]))
        ).status_code == 404
        changed = await matching(
            events,
            lambda e: (
                e.kind == "snapshot" and e.data.get("eta_seconds") != initial.data["eta_seconds"]
            ),
        )
        assert changed.version is None
        assert str(second) not in str(changed.data)
        assert "stops" not in changed.data
        assert changed.data["eta_seconds"] == route["eta_seconds"][str(first)]
        support = await client.post(
            "/api/support/ask",
            headers=auth(first_owner),
            json={"order_id": str(first), "question": "What is the ETA?"},
        )
        assert support.status_code == 200
        assert support.json()["eta_seconds"] == changed.data["eta_seconds"]
        assert str(second) not in support.text
        assert support.json()["delay_reason"] == "AWAITING_PICKUP"

    await set_rider_status(client, rider, first, OrderStatus.PICKED_UP)
    await set_rider_status(client, rider, first, OrderStatus.DELIVERED)
    remaining = (await client.get(route_path, headers=auth(rider))).json()
    assert remaining["active_assignment_count"] == 1
    assert all(stop["order_id"] == str(second) for stop in remaining["stops"])
    support = await client.post(
        "/api/support/ask",
        headers=auth(first_owner),
        json={"order_id": str(first), "question": "Where is my order?"},
    )
    assert support.status_code == 200
    assert support.json()["status"] == "DELIVERED"
    assert support.json()["eta_seconds"] == 0


async def test_bonus_rate_limit_shared_http(scenario: Scenario) -> None:
    rider, other = scenario.actors.riders
    settings = scenario.settings.model_copy(
        update={
            "rate_limit_namespace": f"tomato:test:{uuid4().hex}",
            "rate_limit_location": 2,
            "rate_limit_window_seconds": 10,
        }
    )
    async with network(settings) as a, network(settings) as b:
        await ping(a.client, rider, 0)
        await ping(b.client, rider, 0.001)
        rejected = await a.client.post(
            f"/api/riders/{rider.id}/location",
            headers={**auth(rider), "X-Forwarded-For": "192.0.2.99"},
            json=CENTER,
        )
        assert rejected.status_code == 429
        assert int(rejected.headers["Retry-After"]) >= 1
        assert rejected.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"
        await ping(b.client, other, 0)
        assert (
            await a.client.get(f"/api/riders/{rider.id}/offers", headers=auth(rider))
        ).status_code == 200
        async with a.resources.sessions() as session:
            location = await session.get_one(RiderLocation, rider.id)
            assert location.revision == 2
        print("Shared HTTP limiter:", rejected.status_code, rejected.headers["Retry-After"])
