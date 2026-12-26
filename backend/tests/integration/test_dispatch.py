import asyncio
import json
import logging
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from io import StringIO
from secrets import token_urlsafe
from typing import cast
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy import delete, event, func, insert, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from sqlalchemy.orm.unitofwork import UOWTransaction

from app.actors.models import Actor, ActorRole, RestaurantProfile, RiderProfile
from app.auth.passwords import hash_password
from app.auth.security import TokenSigner
from app.core.config import Settings
from app.core.geography import geography_point
from app.core.logging import application_logger
from app.core.resources import Resources
from app.dispatch.eligibility import OFFER_LIFETIME, occupied_slots
from app.dispatch.models import AssignmentState, DeliveryAssignment, OfferStatus, RiderOffer
from app.dispatch.pressure import measure_pressure
from app.dispatch.queue import Claim, claim_jobs, db_time
from app.dispatch.service import Result, process_claim
from app.dispatch.worker import run_claim, worker_loop
from app.locations.models import RiderLocation
from app.main import create_app
from app.orders import service as order_service
from app.orders.models import DispatchJob, Order, OrderEvent, OrderStatusHistory
from app.orders.policy import OrderStatus, PaymentStatus

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
    pytest.mark.skipif(
        os.environ.get("TOMATO_RUN_INTEGRATION") != "1",
        reason="requires migrated PostgreSQL/PostGIS",
    ),
]

CENTER = geography_point(lat=23.0225, lng=72.5714)


@dataclass
class DispatchFixture:
    resources: Resources
    client: AsyncClient
    settings: Settings
    signer: TokenSigner
    customer: UUID
    restaurant: UUID
    riders: list[UUID] = field(default_factory=list)
    orders: list[UUID] = field(default_factory=list)

    async def make_riders(
        self,
        capacities: list[int],
        *,
        offsets: list[float] | None = None,
        known: bool = True,
    ) -> list[UUID]:
        ids = [uuid4() for _ in capacities]
        self.riders.extend(ids)
        async with self.resources.sessions.begin() as session:
            now = await db_time(session)
            await session.execute(
                insert(Actor),
                [{"id": rider, "role": ActorRole.RIDER, "is_evaluation": True} for rider in ids],
            )
            await session.execute(
                insert(RiderProfile),
                [
                    {"actor_id": rider, "capacity": capacity}
                    for rider, capacity in zip(ids, capacities, strict=True)
                ],
            )
            if known:
                locations = offsets if offsets is not None else [0.0] * len(ids)
                await session.execute(
                    insert(RiderLocation),
                    [
                        {
                            "rider_id": rider,
                            "revision": 1,
                            "last_seen_at": now,
                            "position": geography_point(lat=23.0225, lng=72.5714 + offset),
                        }
                        for rider, offset in zip(ids, locations, strict=True)
                    ],
                )
        return ids

    async def make_orders(
        self,
        count: int,
        *,
        due: bool = True,
        status: OrderStatus = OrderStatus.READY,
        payment: PaymentStatus = PaymentStatus.SUCCEEDED,
    ) -> list[UUID]:
        ids = [uuid4() for _ in range(count)]
        self.orders.extend(ids)
        async with self.resources.sessions.begin() as session:
            now = await db_time(session)
            await session.execute(
                insert(Order),
                [
                    {
                        "id": oid,
                        "customer_id": self.customer,
                        "restaurant_id": self.restaurant,
                        "status": status,
                        "payment_status": payment,
                        "total": 100,
                        "currency": "INR",
                        "delivery_location": CENTER,
                        "version": 1,
                        "created_at": now,
                        "updated_at": now,
                        "ready_at": now if status is OrderStatus.READY else None,
                        "refund_review_required": status is OrderStatus.CANCELLED
                        and payment is PaymentStatus.SUCCEEDED,
                    }
                    for oid in ids
                ],
            )
            await session.execute(
                insert(DispatchJob),
                [
                    {"order_id": oid, "run_after": now if due else now + timedelta(hours=1)}
                    for oid in ids
                ],
            )
        return ids

    async def due(self, *orders: UUID) -> None:
        async with self.resources.sessions.begin() as session:
            await session.execute(
                update(DispatchJob)
                .where(DispatchJob.order_id.in_(orders))
                .values(run_after=func.clock_timestamp())
            )

    async def expire_lease(self, job_id: UUID) -> None:
        async with self.resources.sessions.begin() as session:
            await session.execute(
                update(DispatchJob)
                .where(DispatchJob.id == job_id)
                .values(lease_expires_at=func.clock_timestamp() - text("interval '1 second'"))
            )

    async def claim(self, worker: str = "test", seconds: float = 60) -> Claim:
        (claim,) = await claim_jobs(self.resources.sessions, worker, 1, seconds)
        return claim

    async def work(self) -> Result:
        return await process_claim(self.resources.sessions, await self.claim(), self.settings)

    async def offers(self) -> list[RiderOffer]:
        async with self.resources.sessions() as session:
            return list(
                await session.scalars(
                    select(RiderOffer).where(RiderOffer.order_id.in_(self.orders))
                )
            )

    async def jobs(self) -> list[DispatchJob]:
        async with self.resources.sessions() as session:
            return list(
                await session.scalars(
                    select(DispatchJob).where(DispatchJob.order_id.in_(self.orders))
                )
            )

    async def assignments(self) -> list[DeliveryAssignment]:
        async with self.resources.sessions() as session:
            return list(
                await session.scalars(
                    select(DeliveryAssignment).where(DeliveryAssignment.order_id.in_(self.orders))
                )
            )

    async def slots(self, rider_id: UUID) -> int:
        async with self.resources.sessions() as session:
            return (
                await session.scalars(
                    select(
                        occupied_slots(RiderProfile.actor_id.expression, func.statement_timestamp())
                    ).where(RiderProfile.actor_id == rider_id)
                )
            ).one()

    def token(self, rider: UUID, role: ActorRole = ActorRole.RIDER) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.signer.issue(rider, role, 5)}"}

    async def reserve_fixture(
        self,
        order_id: UUID,
        rider_id: UUID,
        *,
        expired: bool = False,
        assignment: AssignmentState | None = None,
    ) -> UUID:
        offer_id = uuid4()
        async with self.resources.sessions.begin() as session:
            now = await db_time(session)
            created = now - timedelta(seconds=31 if expired else 1)
            await session.execute(
                insert(RiderOffer).values(
                    id=offer_id,
                    order_id=order_id,
                    rider_id=rider_id,
                    status=OfferStatus.PENDING if assignment is None else OfferStatus.ACCEPTED,
                    created_at=created,
                    expires_at=created + OFFER_LIFETIME,
                    accepted_at=now if assignment is not None else None,
                    resolved_at=now if assignment is not None else None,
                )
            )
            if assignment is not None:
                await session.execute(
                    insert(DeliveryAssignment).values(
                        order_id=order_id,
                        rider_id=rider_id,
                        accepted_offer_id=offer_id,
                        state=assignment,
                        accepted_at=now,
                    )
                )
        return offer_id


@pytest_asyncio.fixture
async def dispatch() -> AsyncIterator[DispatchFixture]:
    secret = SecretStr(token_urlsafe(40))
    settings = Settings.from_environment().model_copy(update={"jwt_secret": secret})
    app = create_app(settings, logger=application_logger(StringIO()))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://dispatch.test") as client,
    ):
        resources = cast(Resources, app.state.resources)
        customer, restaurant = uuid4(), uuid4()
        async with resources.sessions.begin() as session:
            await session.execute(
                insert(Actor),
                [
                    {"id": customer, "role": ActorRole.CUSTOMER, "is_evaluation": True},
                    {"id": restaurant, "role": ActorRole.RESTAURANT, "is_evaluation": True},
                ],
            )
            await session.execute(
                insert(RestaurantProfile).values(
                    actor_id=restaurant,
                    name="Dispatch test",
                    pickup_location=CENTER,
                )
            )
        signer = TokenSigner(secret, settings.jwt_issuer, settings.jwt_audience)
        fixture = DispatchFixture(resources, client, settings, signer, customer, restaurant)
        try:
            yield fixture
        finally:
            async with resources.sessions.begin() as session:
                for model in (
                    DeliveryAssignment,
                    RiderOffer,
                    OrderEvent,
                    OrderStatusHistory,
                    DispatchJob,
                ):
                    await session.execute(delete(model).where(model.order_id.in_(fixture.orders)))
                await session.execute(delete(Order).where(Order.id.in_(fixture.orders)))
                await session.execute(
                    delete(Actor).where(Actor.id.in_([customer, restaurant, *fixture.riders]))
                )


async def test_eight_claimers_one_claim_and_skip_locked(dispatch: DispatchFixture) -> None:
    (order,) = await dispatch.make_orders(1)
    async with dispatch.resources.sessions.begin() as lock:
        await lock.execute(
            select(DispatchJob.id).where(DispatchJob.order_id == order).with_for_update()
        )
        assert (
            await asyncio.wait_for(claim_jobs(dispatch.resources.sessions, "skip", 1, 60), 3) == []
        )
    barrier = asyncio.Barrier(8)

    async def worker(index: int) -> list[Claim]:
        await barrier.wait()
        return await claim_jobs(dispatch.resources.sessions, f"claim-{index}", 1, 60)

    claimed = [
        claim for group in await asyncio.gather(*(worker(i) for i in range(8))) for claim in group
    ]
    assert len(claimed) == 1
    job = (await dispatch.jobs())[0]
    assert job.lease_owner == claimed[0].token and job.attempts == 1 and job.state == "LEASED"


@pytest.mark.parametrize("capacities", [[2], [1, 2, 3]])
async def test_parallel_dispatch_with_capacity_contention(
    dispatch: DispatchFixture,
    capacities: list[int],
) -> None:
    riders = await dispatch.make_riders(capacities)
    await dispatch.make_orders(20)
    barrier = asyncio.Barrier(5)

    async def worker(index: int) -> list[Result]:
        claims = await claim_jobs(dispatch.resources.sessions, f"parallel-{index}", 4, 60)
        await barrier.wait()
        return await asyncio.gather(
            *(
                process_claim(dispatch.resources.sessions, claim, dispatch.settings)
                for claim in claims
            )
        )

    outcomes = [
        result for group in await asyncio.gather(*(worker(i) for i in range(5))) for result in group
    ]
    offers = await dispatch.offers()
    assert len(outcomes) == 20
    assert len(offers) == sum(capacities) == len({offer.order_id for offer in offers})
    assert [sum(offer.rider_id == rider for offer in offers) for rider in riders] == capacities
    assert all(job.state == "PENDING" and job.lease_owner is None for job in await dispatch.jobs())


async def test_prefilter_skips_thirty_three_full_and_stale_inactive_neighbors(
    dispatch: DispatchFixture,
) -> None:
    riders = await dispatch.make_riders([1] * 38, offsets=[0, 0, 0.2, *([0.001] * 33), 0.02, 0.03])
    async with dispatch.resources.sessions.begin() as session:
        (await session.get_one(Actor, riders[0])).is_active = False
        await session.execute(
            update(RiderLocation)
            .where(RiderLocation.rider_id == riders[1])
            .values(last_seen_at=func.clock_timestamp() - text("interval '60 seconds'"))
        )
    held = await dispatch.make_orders(33, due=False)
    for order, rider in zip(held, riders[3:36], strict=True):
        await dispatch.reserve_fixture(order, rider)
    await dispatch.make_orders(1)
    assert (await dispatch.work()).rider_id == riders[36]


async def test_uuid_tie_expiry_hides_and_reassigns(dispatch: DispatchFixture) -> None:
    first, second = sorted(await dispatch.make_riders([1, 1]))
    (order,) = await dispatch.make_orders(1)
    assert (await dispatch.work()).rider_id == first
    (offer,) = await dispatch.offers()
    assert offer.expires_at - offer.created_at == OFFER_LIFETIME
    path = f"/api/riders/{first}/offers"
    response = await dispatch.client.get(path, headers=dispatch.token(first))
    assert response.status_code == 200 and response.json() == {
        "offers": [{"offer_id": str(offer.id), "order_id": str(order)}],
    }
    assert (await dispatch.client.get(path)).status_code == 401
    assert (await dispatch.client.get(path, headers=dispatch.token(second))).status_code == 404
    assert (
        await dispatch.client.get(
            path, headers=dispatch.token(dispatch.customer, ActorRole.CUSTOMER)
        )
    ).status_code == 403

    async with dispatch.resources.sessions.begin() as session:
        now = await db_time(session)
        await session.execute(
            update(RiderOffer)
            .where(RiderOffer.id == offer.id)
            .values(created_at=now - OFFER_LIFETIME, expires_at=now)
        )
    assert (await dispatch.client.get(path, headers=dispatch.token(first))).json() == {"offers": []}
    assert (await dispatch.offers())[0].status is OfferStatus.PENDING
    # A different order can use the first rider's slot before cleanup has processed the old offer.
    (other,) = await dispatch.make_orders(1)
    assert (await dispatch.work()).rider_id == first
    await dispatch.due(order)
    assert (await dispatch.work()).outcome == "offer_expired"
    assert (await dispatch.work()).rider_id == second
    offers = await dispatch.offers()
    assert len(offers) == 3 and sum(offer.status is OfferStatus.EXPIRED for offer in offers) == 1
    assert {o.order_id for o in offers if o.status is OfferStatus.PENDING} == {order, other}
    async with dispatch.resources.sessions() as session:
        versions = (
            (
                await session.execute(
                    select(OrderEvent.version, OrderEvent.event_type)
                    .where(OrderEvent.order_id == order)
                    .order_by(OrderEvent.version)
                )
            )
            .tuples()
            .all()
        )
        assert versions == [
            (2, "dispatch.offer_created"),
            (3, "dispatch.offer_expired"),
            (4, "dispatch.offer_created"),
        ]


async def test_no_candidate_remains_queued_and_reconnects(dispatch: DispatchFixture) -> None:
    (rider,) = await dispatch.make_riders([1], known=False)
    (order,) = await dispatch.make_orders(1)
    assert (await dispatch.work()).outcome == "no_candidate"
    (job,) = await dispatch.jobs()
    assert job.state == "PENDING" and job.last_failure_code is None
    assert await claim_jobs(dispatch.resources.sessions, "too-early", 1, 20) == []
    assert not await dispatch.offers()
    ping = await dispatch.client.post(
        f"/api/riders/{rider}/location",
        headers=dispatch.token(rider),
        json={"lat": 23.0225, "lng": 72.5714},
    )
    assert ping.status_code == 200
    await dispatch.due(order)
    assert (await dispatch.work()).rider_id == rider


async def test_lone_rider_gets_cooldown_then_eventual_retry(dispatch: DispatchFixture) -> None:
    (rider,) = await dispatch.make_riders([1])
    (order,) = await dispatch.make_orders(1, due=False)
    expired = await dispatch.reserve_fixture(order, rider, expired=True)
    await dispatch.due(order)
    assert (await dispatch.work()).outcome == "offer_expired"
    assert (await dispatch.work()).outcome == "no_candidate"
    async with dispatch.resources.sessions.begin() as session:
        await session.execute(
            update(RiderOffer)
            .where(RiderOffer.id == expired)
            .values(resolved_at=func.clock_timestamp() - text("interval '20 seconds'"))
        )
    await dispatch.due(order)
    assert (await dispatch.work()).rider_id == rider


async def test_crash_reclaim_fences_old_claim(dispatch: DispatchFixture) -> None:
    await dispatch.make_riders([2])
    await dispatch.make_orders(1)
    abandoned = await dispatch.claim("same-worker")
    await dispatch.expire_lease(abandoned.job_id)
    replacement = await dispatch.claim("same-worker")
    assert replacement.recovered and replacement.token != abandoned.token
    assert (
        await process_claim(dispatch.resources.sessions, replacement, dispatch.settings)
    ).outcome == "offer_created"
    assert (
        await process_claim(dispatch.resources.sessions, abandoned, dispatch.settings)
    ).outcome == "lease_lost"
    assert len(await dispatch.offers()) == 1
    (job,) = await dispatch.jobs()
    assert job.state == "PENDING" and job.attempts == 2


async def test_failure_after_insert_rolls_back_and_worker_retries(
    dispatch: DispatchFixture,
) -> None:
    await dispatch.make_riders([2])
    (order,) = await dispatch.make_orders(1)
    claim = await dispatch.claim()

    def fail_after_flush(session: Session, flush_context: UOWTransaction) -> None:
        if any(isinstance(row, RiderOffer) for row in session.new):
            raise RuntimeError("Controlled rollback")

    logger_stream = StringIO()
    event.listen(Session, "after_flush", fail_after_flush)
    try:
        await run_claim(
            dispatch.resources.sessions,
            claim,
            dispatch.settings,
            application_logger(logger_stream),
            "test",
        )
    finally:
        event.remove(Session, "after_flush", fail_after_flush)
    assert "dispatch_failure" in logger_stream.getvalue()
    assert "Controlled rollback" not in logger_stream.getvalue()
    assert not await dispatch.offers()
    (job,) = await dispatch.jobs()
    assert job.state == "PENDING" and job.last_failure_code == "RuntimeError"
    async with dispatch.resources.sessions() as session:
        assert (await session.get_one(Order, order)).version == 1
        assert not await session.scalar(select(OrderEvent.id).where(OrderEvent.order_id == order))
    await dispatch.due(order)
    assert (await dispatch.work()).outcome == "offer_created"


async def test_worker_rechecks_lease_after_waiting_on_rider(dispatch: DispatchFixture) -> None:
    (rider,) = await dispatch.make_riders([1])
    await dispatch.make_orders(1)
    async with asyncio.timeout(15), asyncio.TaskGroup() as group:
        async with (
            dispatch.resources.sessions.begin() as blocker,
            dispatch.resources.sessions() as monitor,
        ):
            await blocker.execute(
                select(RiderProfile.actor_id)
                .where(RiderProfile.actor_id == rider)
                .with_for_update()
            )
            pid = await blocker.scalar(select(func.pg_backend_pid()))
            claim = await dispatch.claim(seconds=4)
            expiry = (await dispatch.jobs())[0].lease_expires_at
            assert expiry is not None
            task = group.create_task(
                process_claim(dispatch.resources.sessions, claim, dispatch.settings)
            )
            while True:
                await monitor.execute(select(func.pg_stat_clear_snapshot()))
                waiting = await monitor.scalar(
                    text(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE CAST(:pid AS int)=ANY(pg_blocking_pids(pid))"
                    ),
                    {"pid": pid},
                )
                if waiting:
                    break
                assert await db_time(monitor) < expiry
                await asyncio.sleep(0.01)
            await monitor.execute(select(func.pg_sleep_until(expiry + timedelta(milliseconds=5))))
    assert task.result().outcome == "lease_lost"
    assert not await dispatch.offers()
    assert (await dispatch.work()).outcome == "offer_created"


async def test_ineligible_orders_and_assignment_slots(dispatch: DispatchFixture) -> None:
    first, second = await dispatch.make_riders([2, 1], offsets=[0, 0.005])
    active, picked, delivered = await dispatch.make_orders(3, due=False)
    await dispatch.reserve_fixture(active, first, assignment=AssignmentState.ACTIVE)
    await dispatch.reserve_fixture(picked, first, assignment=AssignmentState.PICKED_UP)
    await dispatch.reserve_fixture(delivered, second, assignment=AssignmentState.DELIVERED)
    (cancelled,) = await dispatch.make_orders(1, status=OrderStatus.CANCELLED)
    (unpaid,) = await dispatch.make_orders(
        1, status=OrderStatus.PLACED, payment=PaymentStatus.PENDING
    )
    (finished,) = await dispatch.make_orders(1, status=OrderStatus.DELIVERED)
    await dispatch.due(active)
    await dispatch.make_orders(1)

    claims = await claim_jobs(dispatch.resources.sessions, "test-ineligible", 6, 60)
    results = {
        claim.order_id: await process_claim(dispatch.resources.sessions, claim, dispatch.settings)
        for claim in claims
    }
    assert all(
        results[order].outcome == "order_ineligible"
        for order in (active, cancelled, unpaid, finished)
    )
    allocated = [result for result in results.values() if result.outcome == "offer_created"]
    assert len(allocated) == 1 and allocated[0].rider_id == second


async def test_database_constraints_reject_duplicate_pending_and_mismatched_assignment(
    dispatch: DispatchFixture,
) -> None:
    first, second = await dispatch.make_riders([2, 2])
    (order,) = await dispatch.make_orders(1, due=False)
    offer_id = await dispatch.reserve_fixture(order, first)
    with pytest.raises(IntegrityError):
        await dispatch.reserve_fixture(order, second)
    with pytest.raises(IntegrityError):
        async with dispatch.resources.sessions.begin() as session:
            await session.execute(
                insert(DeliveryAssignment).values(
                    order_id=order,
                    rider_id=second,
                    accepted_offer_id=offer_id,
                    state=AssignmentState.ACTIVE,
                    accepted_at=func.clock_timestamp(),
                )
            )


async def test_early_job_and_ineligible_order_preserve_offer_history(
    dispatch: DispatchFixture,
) -> None:
    (rider,) = await dispatch.make_riders([1])
    (order,) = await dispatch.make_orders(1)
    assert (await dispatch.work()).outcome == "offer_created"
    await dispatch.due(order)
    assert (await dispatch.work()).outcome == "offer_still_pending"
    async with dispatch.resources.sessions.begin() as session:
        await session.execute(
            update(Order)
            .where(Order.id == order)
            .values(status=OrderStatus.CANCELLED, refund_review_required=True)
        )
    await dispatch.due(order)
    assert (await dispatch.work()).outcome == "offer_revoked"
    (offer,) = await dispatch.offers()
    assert offer.status is OfferStatus.REVOKED and offer.resolution_reason == "order_ineligible"
    assert (await dispatch.jobs())[0].state == "DONE"
    response = await dispatch.client.get(
        f"/api/riders/{rider}/offers", headers=dispatch.token(rider)
    )
    assert response.json() == {"offers": []}


async def test_assignment_uniqueness_and_strict_expiration_constraints(
    dispatch: DispatchFixture,
) -> None:
    first, second = await dispatch.make_riders([2, 2])
    (order,) = await dispatch.make_orders(1, due=False)
    accepted = await dispatch.reserve_fixture(order, first, assignment=AssignmentState.ACTIVE)
    with pytest.raises(IntegrityError):
        async with dispatch.resources.sessions.begin() as session:
            await session.execute(
                insert(DeliveryAssignment).values(
                    order_id=order,
                    rider_id=first,
                    accepted_offer_id=accepted,
                    state=AssignmentState.DELIVERED,
                    accepted_at=func.clock_timestamp(),
                )
            )
    with pytest.raises(IntegrityError):
        await dispatch.reserve_fixture(order, second, assignment=AssignmentState.PICKED_UP)
    with pytest.raises(IntegrityError):
        async with dispatch.resources.sessions.begin() as session:
            offer = await session.get_one(RiderOffer, accepted)
            offer.accepted_at = offer.expires_at


async def test_worker_starts_every_claim_and_drains_on_stop(dispatch: DispatchFixture) -> None:
    await dispatch.make_riders([1, 1, 1, 1, 1])
    await dispatch.make_orders(5)
    stop = asyncio.Event()
    logs = StringIO()
    settings = dispatch.settings.model_copy(
        update={
            "dispatch_worker_concurrency": 2,
            "dispatch_claim_batch_size": 8,
        }
    )

    class StopAfterOffers(logging.Handler):
        completed = 0

        def emit(self, record: logging.LogRecord) -> None:
            if json.loads(record.getMessage())["event"] == "offer_created":
                self.completed += 1
                if self.completed == 5:
                    stop.set()

    logger = application_logger(logs)
    logger.addHandler(StopAfterOffers())
    async with asyncio.timeout(15):
        await worker_loop(dispatch.resources.sessions, settings, stop, logger, "drain-test")
    records = [json.loads(line) for line in logs.getvalue().splitlines()]
    assert [row["count"] for row in records if row["event"] == "dispatch_claimed"] == [2, 2, 1]
    assert sum(row["event"] == "offer_created" for row in records) == 5
    assert all(job.state == "PENDING" and job.lease_owner is None for job in await dispatch.jobs())


async def accept_http(
    dispatch: DispatchFixture, rider: UUID, offer: UUID, *, empty_json: bool = False
) -> Response:
    return await dispatch.client.post(
        f"/api/riders/{rider}/offers/{offer}/accept",
        headers=dispatch.token(rider),
        json={} if empty_json else None,
    )


async def status_http(
    dispatch: DispatchFixture, rider: UUID, order: UUID, status: OrderStatus
) -> Response:
    return await dispatch.client.post(
        f"/api/orders/{order}/status", headers=dispatch.token(rider), json={"status": status}
    )


async def wait_for_lock(monitor: AsyncSession, blocker_pid: int, *, waiters: int = 1) -> None:
    blocking_tree = text(
        "WITH RECURSIVE blocked(pid) AS ("
        " SELECT CAST(:blocker AS integer)"
        " UNION SELECT activity.pid FROM pg_stat_activity AS activity"
        " JOIN blocked ON blocked.pid = ANY(pg_blocking_pids(activity.pid))"
        ") SELECT count(*) - 1 FROM blocked"
    )
    async with asyncio.timeout(10):
        while True:
            await monitor.execute(select(func.pg_stat_clear_snapshot()))
            count = await monitor.scalar(blocking_tree, {"blocker": blocker_pid})
            if count >= waiters:
                return
            await asyncio.sleep(0.01)


def assert_error(response: Response, status: int, code: str) -> None:
    assert response.status_code == status, response.json()
    envelope = response.json()["error"]
    assert envelope["code"] == code
    assert envelope["request_id"] == response.headers["X-Request-ID"]


async def test_twenty_acceptances_one_assignment_and_event(dispatch: DispatchFixture) -> None:
    (rider,) = await dispatch.make_riders([2])
    (order,) = await dispatch.make_orders(1)
    assert (await dispatch.work()).outcome == "offer_created"
    (offer,) = await dispatch.offers()

    async with asyncio.TaskGroup() as group:
        async with (
            dispatch.resources.sessions.begin() as blocker,
            dispatch.resources.sessions() as monitor,
        ):
            await order_service.lock_order(blocker, order)
            pid = cast(int, await blocker.scalar(select(func.pg_backend_pid())))
            tasks = [
                group.create_task(accept_http(dispatch, rider, offer.id, empty_json=index % 2 == 0))
                for index in range(20)
            ]
            await wait_for_lock(monitor, pid)
    results = [task.result() for task in tasks]
    assert {response.status_code for response in results} == {200}
    body = results[0].json()
    assert all(response.json() == body for response in results)
    assert set(body) == {
        "offer_id",
        "order_id",
        "assignment_id",
        "rider_id",
        "status",
        "order_status",
        "accepted_at",
    }
    assert body["status"] == "ACCEPTED" and body["order_status"] == "READY"
    (assignment,) = await dispatch.assignments()
    assert body["assignment_id"] == str(assignment.id)
    assert await dispatch.slots(rider) == 1
    (job,) = await dispatch.jobs()
    assert (job.state, job.lease_owner, job.lease_expires_at) == ("DONE", None, None)
    assert (
        await dispatch.client.get(f"/api/riders/{rider}/offers", headers=dispatch.token(rider))
    ).json() == {"offers": []}
    async with dispatch.resources.sessions() as session:
        (accepted,) = list(
            await session.scalars(
                select(OrderEvent).where(
                    OrderEvent.order_id == order, OrderEvent.event_type == "dispatch.offer_accepted"
                )
            )
        )
        assert accepted.payload["assignment_id"] == str(assignment.id)
        assert accepted.occurred_at == assignment.accepted_at


async def test_two_acceptances_and_competing_worker_preserve_slots(
    dispatch: DispatchFixture,
) -> None:
    (rider,) = await dispatch.make_riders([2])
    first, second, queued = await dispatch.make_orders(3, due=False)
    offers = [await dispatch.reserve_fixture(order, rider) for order in (first, second)]
    await dispatch.due(queued)
    claim = await dispatch.claim()
    async with asyncio.TaskGroup() as group:
        async with (
            dispatch.resources.sessions.begin() as blocker,
            dispatch.resources.sessions() as monitor,
        ):
            await blocker.execute(
                select(RiderProfile.actor_id)
                .where(RiderProfile.actor_id == rider)
                .with_for_update()
            )
            pid = cast(int, await blocker.scalar(select(func.pg_backend_pid())))
            acceptances = [
                group.create_task(accept_http(dispatch, rider, offer)) for offer in offers
            ]
            worker = group.create_task(
                process_claim(dispatch.resources.sessions, claim, dispatch.settings)
            )
            await wait_for_lock(monitor, pid)
            assert await dispatch.slots(rider) == 2
    assert [task.result().status_code for task in acceptances] == [200, 200]
    assert worker.result().outcome == "no_candidate"
    assert len(await dispatch.offers()) == len(await dispatch.assignments()) == 2
    assert await dispatch.slots(rider) == 2


async def test_acceptance_fences_worker_already_waiting_for_order(
    dispatch: DispatchFixture,
) -> None:
    (rider,) = await dispatch.make_riders([1])
    (order,) = await dispatch.make_orders(1)
    offer = await dispatch.reserve_fixture(order, rider)
    claim = await dispatch.claim()
    async with asyncio.TaskGroup() as group:
        async with (
            dispatch.resources.sessions.begin() as blocker,
            dispatch.resources.sessions() as monitor,
        ):
            await order_service.lock_order(blocker, order)
            pid = cast(int, await blocker.scalar(select(func.pg_backend_pid())))
            acceptance = group.create_task(accept_http(dispatch, rider, offer))
            await wait_for_lock(monitor, pid)
            stale = group.create_task(
                process_claim(dispatch.resources.sessions, claim, dispatch.settings)
            )
            await wait_for_lock(monitor, pid, waiters=2)
    assert acceptance.result().status_code == 200
    assert stale.result().outcome == "lease_lost"
    (job,) = await dispatch.jobs()
    assert (job.state, job.lease_owner, job.lease_expires_at) == ("DONE", None, None)
    assert len(await dispatch.offers()) == len(await dispatch.assignments()) == 1


@pytest.mark.parametrize("blocking_row", ["rider_profile", "actor"])
async def test_acceptance_uses_database_time_after_lock_wait(
    dispatch: DispatchFixture,
    blocking_row: str,
) -> None:
    (rider,) = await dispatch.make_riders([1])
    (order,) = await dispatch.make_orders(1, due=False)
    offer_id = await dispatch.reserve_fixture(order, rider)
    async with dispatch.resources.sessions.begin() as session:
        offer = await session.get_one(RiderOffer, offer_id)
        expiry = await db_time(session) + timedelta(seconds=3)
        offer.expires_at = expiry
        offer.created_at = expiry - OFFER_LIFETIME
    async with asyncio.TaskGroup() as group:
        async with (
            dispatch.resources.sessions.begin() as blocker,
            dispatch.resources.sessions() as monitor,
        ):
            # The account lock is taken during eligibility, after the first expiry check.
            key = Actor.id if blocking_row == "actor" else RiderProfile.actor_id
            await blocker.execute(select(key).where(key == rider).with_for_update())
            pid = cast(int, await blocker.scalar(select(func.pg_backend_pid())))
            outcome = group.create_task(accept_http(dispatch, rider, offer_id))
            await wait_for_lock(monitor, pid)
            assert await db_time(monitor) < expiry
            await monitor.execute(select(func.pg_sleep_until(expiry + timedelta(milliseconds=10))))
    assert_error(outcome.result(), 409, "OFFER_EXPIRED")
    assert not await dispatch.assignments()
    (offer,) = await dispatch.offers()
    assert offer.status is OfferStatus.PENDING  # Worker owns expiry cleanup.
    await dispatch.due(order)
    assert (await dispatch.work()).outcome == "offer_expired"


async def test_expiry_wins_and_only_replacement_can_accept(dispatch: DispatchFixture) -> None:
    first, second = await dispatch.make_riders([1, 1], offsets=[0, 0.001])
    (order,) = await dispatch.make_orders(1)
    old = await dispatch.reserve_fixture(order, first, expired=True)
    assert (await dispatch.work()).outcome == "offer_expired"
    assert_error(await accept_http(dispatch, first, old), 409, "OFFER_EXPIRED")
    assert (await dispatch.work()).outcome == "offer_created"
    replacement = next(offer for offer in await dispatch.offers() if offer.rider_id == second)
    async with asyncio.TaskGroup() as group:
        async with (
            dispatch.resources.sessions.begin() as blocker,
            dispatch.resources.sessions() as monitor,
        ):
            await order_service.lock_order(blocker, order)
            pid = cast(int, await blocker.scalar(select(func.pg_backend_pid())))
            expired = group.create_task(accept_http(dispatch, first, old))
            current = group.create_task(accept_http(dispatch, second, replacement.id))
            await wait_for_lock(monitor, pid)
    assert_error(expired.result(), 409, "OFFER_EXPIRED")
    assert current.result().status_code == 200
    (assignment,) = await dispatch.assignments()
    assert assignment.rider_id == second and assignment.accepted_offer_id == replacement.id


async def test_offer_and_fulfillment_authorization(dispatch: DispatchFixture) -> None:
    owner, other = await dispatch.make_riders([1, 1])
    (order,) = await dispatch.make_orders(1, due=False)
    offer = await dispatch.reserve_fixture(order, owner)
    admin = uuid4()
    dispatch.riders.append(admin)
    password_hash = await hash_password(token_urlsafe(24))
    async with dispatch.resources.sessions.begin() as session:
        await session.execute(
            insert(Actor).values(
                id=admin,
                role=ActorRole.ADMIN,
                email=f"{admin}@example.invalid",
                password_hash=password_hash,
            )
        )

    route = f"/api/riders/{owner}/offers/{offer}/accept"
    for actor, role in (
        (admin, ActorRole.ADMIN),
        (dispatch.customer, ActorRole.CUSTOMER),
        (dispatch.restaurant, ActorRole.RESTAURANT),
    ):
        assert_error(
            await dispatch.client.post(route, headers=dispatch.token(actor, role)), 403, "FORBIDDEN"
        )
    for headers, code in (
        ({}, "AUTHENTICATION_REQUIRED"),
        ({"Authorization": "Bearer invalid"}, "INVALID_TOKEN"),
        (
            {"Authorization": f"Bearer {dispatch.signer.issue(owner, ActorRole.RIDER, -1)}"},
            "INVALID_TOKEN",
        ),
    ):
        assert_error(await dispatch.client.post(route, headers=headers), 401, code)
    assert_error(await dispatch.client.post(route, headers=dispatch.token(other)), 404, "NOT_FOUND")
    assert_error(await accept_http(dispatch, other, offer), 404, "NOT_FOUND")
    assert_error(await accept_http(dispatch, owner, uuid4()), 404, "NOT_FOUND")
    order_route = f"/api/orders/{order}"
    assert_error(
        await dispatch.client.get(order_route, headers=dispatch.token(owner)), 404, "NOT_FOUND"
    )
    assert (await accept_http(dispatch, owner, offer)).status_code == 200
    assert_error(
        await dispatch.client.get(order_route, headers=dispatch.token(other)), 404, "NOT_FOUND"
    )
    for state in (OrderStatus.PICKED_UP, OrderStatus.DELIVERED):
        assert_error(await status_http(dispatch, other, order, state), 404, "NOT_FOUND")
    active = await dispatch.client.get(order_route, headers=dispatch.token(owner))
    assert active.status_code == 200
    assert (
        active.json()["pickup_location"]
        == active.json()["delivery_location"]
        == {"lat": 23.0225, "lng": 72.5714}
    )
    assert active.json()["assignment"]["state"] == "ACTIVE"
    for actor, role in (
        (admin, ActorRole.ADMIN),
        (dispatch.customer, ActorRole.CUSTOMER),
        (dispatch.restaurant, ActorRole.RESTAURANT),
    ):
        view = await dispatch.client.get(order_route, headers=dispatch.token(actor, role))
        assert view.status_code == 200
        assert view.json()["assignment"]["rider_id"] == str(owner)
        assert ("delivery_location" in view.json()) == (role is not ActorRole.ADMIN)
        assert_error(
            await dispatch.client.post(
                f"{order_route}/status",
                headers=dispatch.token(actor, role),
                json={"status": "PICKED_UP"},
            ),
            403,
            "FORBIDDEN",
        )


@pytest.mark.parametrize("change", ["stale", "capacity", "deactivated_during_wait", "left_radius"])
async def test_acceptance_uses_current_rider_eligibility(
    dispatch: DispatchFixture, change: str
) -> None:
    (rider,) = await dispatch.make_riders([2])
    first, second = await dispatch.make_orders(2, due=False)
    offer = await dispatch.reserve_fixture(first, rider)
    if change == "capacity":
        await dispatch.reserve_fixture(second, rider)

    async with asyncio.TaskGroup() as group:
        async with (
            dispatch.resources.sessions.begin() as blocker,
            dispatch.resources.sessions() as monitor,
        ):
            if change == "stale":
                await blocker.execute(
                    update(RiderLocation)
                    .where(RiderLocation.rider_id == rider)
                    .values(last_seen_at=func.clock_timestamp() - text("interval '61 seconds'"))
                )
            elif change == "capacity":
                await blocker.execute(
                    update(RiderProfile).where(RiderProfile.actor_id == rider).values(capacity=1)
                )
            elif change == "deactivated_during_wait":
                await blocker.execute(
                    update(Actor).where(Actor.id == rider).values(is_active=False)
                )
            else:
                await blocker.execute(
                    update(RiderLocation)
                    .where(RiderLocation.rider_id == rider)
                    .values(position=geography_point(lat=23.5, lng=73.0))
                )
            await order_service.lock_order(blocker, first)
            pid = cast(int, await blocker.scalar(select(func.pg_backend_pid())))
            task = group.create_task(accept_http(dispatch, rider, offer))
            await wait_for_lock(monitor, pid)
    if change == "left_radius":
        assert task.result().status_code == 200
        assert len(await dispatch.assignments()) == 1
        return
    assert_error(task.result(), 409, "RIDER_INELIGIBLE")
    assert not await dispatch.assignments()
    assert await dispatch.slots(rider) == int(change == "capacity")
    job = next(job for job in await dispatch.jobs() if job.order_id == first)
    stored = next(item for item in await dispatch.offers() if item.id == offer)
    assert stored.status is OfferStatus.REVOKED and job.state == "PENDING"
    async with dispatch.resources.sessions() as session:
        assert job.run_after <= await db_time(session)
        resolution = await session.scalar(
            select(OrderEvent.event_type).where(OrderEvent.order_id == first)
        )
        assert resolution == "dispatch.offer_revoked"
    if change == "deactivated_during_wait":
        assert_error(await accept_http(dispatch, rider, offer), 401, "INVALID_TOKEN")
    else:
        assert_error(await accept_http(dispatch, rider, offer), 409, "OFFER_REVOKED")


async def test_defensive_acceptance_and_assignment_conflicts(dispatch: DispatchFixture) -> None:
    first, second = await dispatch.make_riders([2, 2])
    (placed,) = await dispatch.make_orders(
        1, status=OrderStatus.PLACED, payment=PaymentStatus.PENDING
    )
    (assigned,) = await dispatch.make_orders(1, due=False)
    unpaid_offer = await dispatch.reserve_fixture(placed, first)
    stored = await dispatch.reserve_fixture(assigned, second, assignment=AssignmentState.PICKED_UP)
    competing = await dispatch.reserve_fixture(assigned, first)

    assert_error(await accept_http(dispatch, first, unpaid_offer), 409, "ORDER_NOT_READY")
    assert_error(await accept_http(dispatch, first, competing), 409, "ORDER_ALREADY_ASSIGNED")
    assert_error(
        await status_http(dispatch, second, assigned, OrderStatus.PICKED_UP),
        409,
        "INVALID_ASSIGNMENT_TRANSITION",
    )
    assert {offer.id: offer.status for offer in await dispatch.offers()} == {
        unpaid_offer: OfferStatus.PENDING,
        stored: OfferStatus.ACCEPTED,
        competing: OfferStatus.PENDING,
    }
    (assignment,) = await dispatch.assignments()
    assert assignment.state is AssignmentState.PICKED_UP


async def test_pickup_delivery_races_and_terminal_replay(dispatch: DispatchFixture) -> None:
    (rider,) = await dispatch.make_riders([1])
    (order,) = await dispatch.make_orders(1, due=False)
    offer = await dispatch.reserve_fixture(order, rider)
    accepted = (await accept_http(dispatch, rider, offer)).json()
    assert_error(
        await status_http(dispatch, rider, order, OrderStatus.DELIVERED),
        409,
        "INVALID_ORDER_TRANSITION",
    )
    for state, occupied in ((OrderStatus.PICKED_UP, 1), (OrderStatus.DELIVERED, 0)):
        async with asyncio.TaskGroup() as group:
            async with (
                dispatch.resources.sessions.begin() as blocker,
                dispatch.resources.sessions() as monitor,
            ):
                await order_service.lock_order(blocker, order)
                pid = cast(int, await blocker.scalar(select(func.pg_backend_pid())))
                tasks = [
                    group.create_task(status_http(dispatch, rider, order, state)) for _ in range(8)
                ]
                await wait_for_lock(monitor, pid)
        results = [task.result() for task in tasks]
        assert sorted(response.status_code for response in results) == [200, *([409] * 7)]
        assert await dispatch.slots(rider) == occupied
    # A committed acceptance remains replayable after its original deadline.
    async with dispatch.resources.sessions.begin() as session:
        stored = await session.get_one(RiderOffer, offer)
        assert stored.accepted_at is not None
        stored.created_at = stored.accepted_at - OFFER_LIFETIME + timedelta(microseconds=1)
        stored.expires_at = stored.created_at + OFFER_LIFETIME
    replay = await accept_http(dispatch, rider, offer)
    assert replay.status_code == 200
    assert replay.json() == {**accepted, "order_status": "DELIVERED"}
    assert await dispatch.slots(rider) == 0
    (assignment,) = await dispatch.assignments()
    assert assignment.state is AssignmentState.DELIVERED
    (job,) = await dispatch.jobs()
    assert job.state == "DONE"
    view = (await dispatch.client.get(f"/api/orders/{order}", headers=dispatch.token(rider))).json()
    assert view["assignment"]["state"] == "DELIVERED"
    assert "pickup_location" not in view and "delivery_location" not in view
    async with dispatch.resources.sessions() as session:
        delivered = await session.get_one(Order, order)
        assert assignment.picked_up_at == delivered.picked_up_at
        assert assignment.delivered_at == delivered.delivered_at
        history = list(
            await session.scalars(
                select(OrderStatusHistory.new_status)
                .where(OrderStatusHistory.order_id == order)
                .order_by(OrderStatusHistory.version)
            )
        )
        assert history == [OrderStatus.PICKED_UP, OrderStatus.DELIVERED]
        events = list(
            await session.scalars(
                select(OrderEvent).where(OrderEvent.order_id == order).order_by(OrderEvent.version)
            )
        )
        assert [entry.event_type for entry in events] == [
            "dispatch.offer_accepted",
            "order.status_changed",
            "order.status_changed",
        ]
        assert [entry.payload["assignment_state"] for entry in events] == [
            "ACTIVE",
            "PICKED_UP",
            "DELIVERED",
        ]


async def test_delivery_races_with_workers_for_released_slot(dispatch: DispatchFixture) -> None:
    (rider,) = await dispatch.make_riders([2])
    delivering, other, *backlog = await dispatch.make_orders(5, due=False)
    for order in (delivering, other):
        offer = await dispatch.reserve_fixture(order, rider)
        assert (await accept_http(dispatch, rider, offer)).status_code == 200
    assert (
        await status_http(dispatch, rider, delivering, OrderStatus.PICKED_UP)
    ).status_code == 200
    await dispatch.due(*backlog)
    claims = [await dispatch.claim(f"turnover-{index}") for index in range(len(backlog))]
    async with asyncio.TaskGroup() as group:
        async with (
            dispatch.resources.sessions.begin() as blocker,
            dispatch.resources.sessions() as monitor,
        ):
            await blocker.execute(
                select(RiderProfile.actor_id)
                .where(RiderProfile.actor_id == rider)
                .with_for_update()
            )
            pid = cast(int, await blocker.scalar(select(func.pg_backend_pid())))
            delivery = group.create_task(
                status_http(dispatch, rider, delivering, OrderStatus.DELIVERED)
            )
            workers = [
                group.create_task(
                    process_claim(dispatch.resources.sessions, claim, dispatch.settings)
                )
                for claim in claims
            ]
            await wait_for_lock(monitor, pid)
            assert await dispatch.slots(rider) == 2
    assert delivery.result().status_code == 200
    outcomes = [task.result().outcome for task in workers]
    assert outcomes.count("offer_created") <= 1
    assert all(outcome in {"offer_created", "no_candidate"} for outcome in outcomes)
    assert await dispatch.slots(rider) <= 2
    if "offer_created" not in outcomes:
        await dispatch.due(*backlog)
        assert (await dispatch.work()).outcome == "offer_created"
    assert await dispatch.slots(rider) == 2


async def test_acceptance_rolls_back_assignment_offer_event_and_queue(
    dispatch: DispatchFixture,
) -> None:
    (rider,) = await dispatch.make_riders([1])
    (order,) = await dispatch.make_orders(1)
    offer = await dispatch.reserve_fixture(order, rider)
    claim = await dispatch.claim()

    def fail_after_insert(session: Session, flush_context: UOWTransaction) -> None:
        if any(isinstance(row, DeliveryAssignment) for row in session.new):
            raise RuntimeError("Controlled acceptance failure")

    event.listen(Session, "after_flush", fail_after_insert)
    try:
        assert_error(await accept_http(dispatch, rider, offer), 500, "INTERNAL_ERROR")
    finally:
        event.remove(Session, "after_flush", fail_after_insert)
    assert not await dispatch.assignments()
    assert (await dispatch.offers())[0].status is OfferStatus.PENDING
    assert await dispatch.slots(rider) == 1
    (job,) = await dispatch.jobs()
    assert job.state == "LEASED" and job.lease_owner == claim.token
    async with dispatch.resources.sessions() as session:
        assert not await session.scalar(select(OrderEvent.id).where(OrderEvent.order_id == order))
        assert (await session.get_one(Order, order)).version == 1
    assert (await accept_http(dispatch, rider, offer)).status_code == 200
    assert len(await dispatch.assignments()) == 1
    assert (await dispatch.jobs())[0].state == "DONE"


async def test_delivery_rolls_back_order_actor_capacity_and_history(
    dispatch: DispatchFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    (rider,) = await dispatch.make_riders([1])
    (order,) = await dispatch.make_orders(1, due=False)
    offer = await dispatch.reserve_fixture(order, rider)
    assert (await accept_http(dispatch, rider, offer)).status_code == 200
    assert (await status_http(dispatch, rider, order, OrderStatus.PICKED_UP)).status_code == 200

    def before_order_event(
        session: AsyncSession,
        row: Order,
        previous: OrderStatus,
        actor: UUID,
        now: datetime,
        *,
        assignment: DeliveryAssignment,
    ) -> None:
        assert row.status is OrderStatus.DELIVERED and assignment.state is AssignmentState.DELIVERED
        raise RuntimeError("Controlled delivery failure")

    with monkeypatch.context() as patch:
        patch.setattr(order_service, "record_status", before_order_event)
        assert_error(
            await status_http(dispatch, rider, order, OrderStatus.DELIVERED), 500, "INTERNAL_ERROR"
        )
    assert await dispatch.slots(rider) == 1
    (assignment,) = await dispatch.assignments()
    assert assignment.state is AssignmentState.PICKED_UP and assignment.delivered_at is None
    async with dispatch.resources.sessions() as session:
        state = await session.get_one(Order, order)
        assert state.status is OrderStatus.PICKED_UP and state.delivered_at is None
        assert not await session.scalar(
            select(OrderStatusHistory.version).where(
                OrderStatusHistory.order_id == order,
                OrderStatusHistory.new_status == OrderStatus.DELIVERED,
            )
        )
        assert not await session.scalar(
            select(OrderEvent.id).where(
                OrderEvent.order_id == order, OrderEvent.version > state.version
            )
        )
    assert (await status_http(dispatch, rider, order, OrderStatus.DELIVERED)).status_code == 200
    assert await dispatch.slots(rider) == 0


async def test_bonus_surge_expands_radius_and_tracks_reserved_supply(
    dispatch: DispatchFixture,
) -> None:
    far, farther = await dispatch.make_riders([1, 1], offsets=[0.075, 0.085])
    admin = uuid4()
    dispatch.riders.append(admin)
    password_hash = await hash_password(token_urlsafe(24))
    async with dispatch.resources.sessions.begin() as session:
        await session.execute(
            insert(Actor).values(
                id=admin,
                role=ActorRole.ADMIN,
                email=f"{admin}@example.invalid",
                password_hash=password_hash,
            )
        )
    path = "/api/admin/dispatch/pressure?lat=23.0225&lng=72.5714"
    headers = dispatch.token(admin, ActorRole.ADMIN)
    normal = await dispatch.client.get(path, headers=headers)
    assert normal.status_code == 200 and normal.json()["surge_level"] == "NORMAL"
    assert normal.json()["retry_seconds"] == 2
    (order,) = await dispatch.make_orders(1)
    high = await dispatch.client.get(path, headers=headers)
    assert high.status_code == 200
    before = high.json()
    assert before["waiting_orders"] == 1 and before["available_slots"] == 0
    assert before["surge_level"] == "HIGH" and before["effective_radius_meters"] == 10000
    assert before["retry_seconds"] == 1
    assert (await dispatch.work()).rider_id == far
    selected = await dispatch.client.get(f"/api/riders/{far}/offers", headers=dispatch.token(far))
    assert selected.json()["offers"][0]["order_id"] == str(order)
    assert (
        await dispatch.client.get(f"/api/riders/{farther}/offers", headers=dispatch.token(farther))
    ).json()["offers"] == []
    async with dispatch.resources.sessions() as session:
        after = await measure_pressure(session, dispatch.settings, CENTER)
    assert after.waiting_orders == 0 and after.surge_level == "NORMAL"
    print(
        "HTTP pressure normal/high and reserved supply:",
        normal.json(),
        before,
        after.model_dump_json(),
    )


async def test_bonus_pressure_reservations_expiry_and_inactive_riders(
    dispatch: DispatchFixture,
) -> None:
    rider, offline = await dispatch.make_riders([2, 5])
    first, second, third = await dispatch.make_orders(3, due=False)
    async with dispatch.resources.sessions.begin() as session:
        await session.execute(update(Actor).where(Actor.id == offline).values(is_active=False))
    await dispatch.reserve_fixture(first, rider, assignment=AssignmentState.ACTIVE)
    await dispatch.reserve_fixture(second, rider, expired=True)
    async with dispatch.resources.sessions() as session:
        result = await measure_pressure(session, dispatch.settings, CENTER)
    assert result.waiting_orders == 2 and result.available_slots == 1
    assert result.surge_level == "ELEVATED"
    await dispatch.reserve_fixture(third, rider)
    async with dispatch.resources.sessions() as session:
        result = await measure_pressure(session, dispatch.settings, CENTER)
    assert result.waiting_orders == 1 and result.available_slots == 0
    assert result.surge_level == "HIGH"


async def test_console_reads_are_scoped_and_show_persisted_dispatch(
    dispatch: DispatchFixture,
) -> None:
    stranger, admin = uuid4(), uuid4()
    dispatch.riders.extend((stranger, admin))
    async with dispatch.resources.sessions.begin() as session:
        await session.execute(
            insert(Actor).values(id=stranger, role=ActorRole.CUSTOMER, is_evaluation=True)
        )
        await session.execute(
            insert(Actor).values(
                id=admin,
                role=ActorRole.ADMIN,
                email=f"{admin.hex}@example.com",
                password_hash=await hash_password(token_urlsafe(24)),
            )
        )
    (rider,) = await dispatch.make_riders([1])
    order, _ = await dispatch.make_orders(2)
    result = await dispatch.work()
    assert result.outcome == "offer_created"
    customer_headers = dispatch.token(dispatch.customer, ActorRole.CUSTOMER)
    stranger_headers = dispatch.token(stranger, ActorRole.CUSTOMER)
    restaurant_headers = dispatch.token(dispatch.restaurant, ActorRole.RESTAURANT)
    admin_headers = dispatch.token(admin, ActorRole.ADMIN)

    listing = "/api/console/orders"
    response = await dispatch.client.get(listing, headers=customer_headers, params={"limit": 1})
    assert response.status_code == 200
    assert response.json()["more"] and len(response.json()["items"]) == 1
    assert "delivery_location" not in response.json()["items"][0]
    response = await dispatch.client.get(listing, headers=restaurant_headers)
    assert len(response.json()["items"]) == 2
    response = await dispatch.client.get(listing, headers=stranger_headers)
    assert response.status_code == 200 and response.json()["items"] == []
    assert (await dispatch.client.get(listing, headers=dispatch.token(rider))).json()["items"] == []
    assert (
        await dispatch.client.get(listing, headers=admin_headers, params={"limit": 101})
    ).status_code == 422

    pickup = f"{listing}/{order}/pickup"
    assert (await dispatch.client.get(pickup, headers=customer_headers)).json() == {
        "lat": 23.0225,
        "lng": 72.5714,
    }
    assert (await dispatch.client.get(pickup, headers=stranger_headers)).status_code == 404

    overview_url = "/api/console/overview"
    assert (await dispatch.client.get(overview_url, headers=customer_headers)).status_code == 403
    overview = await dispatch.client.get(
        overview_url, headers=admin_headers, params={"online": True}
    )
    assert overview.status_code == 200
    assert overview.json()["pending_offers"] >= 1
    assert (
        next(row for row in overview.json()["riders"] if row["id"] == str(rider))["occupied"] == 1
    )
    response = await dispatch.client.get("/api/console/rider", headers=dispatch.token(rider))
    assert response.status_code == 200
    panel = response.json()
    assert panel["rider"]["id"] == str(rider)
    assert panel["rider"]["occupied"] == 1
    assert len(panel["offers"]) == 1
    offered_order = panel["offers"][0]["order_id"]
    inspect_url = f"/api/console/dispatch/{offered_order}"
    assert (await dispatch.client.get(inspect_url, headers=customer_headers)).status_code == 403
    response = await dispatch.client.get(inspect_url, headers=admin_headers)
    assert response.status_code == 200
    detail = response.json()
    assert detail["offers"][0]["expires_at"] == panel["offers"][0]["expires_at"]
    assert any(event["kind"] == "dispatch.offer_created" for event in detail["events"])
    assert "delivery_location" not in detail["order"]
