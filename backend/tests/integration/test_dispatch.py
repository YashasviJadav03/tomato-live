import asyncio
import json
import logging
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import timedelta
from io import StringIO
from secrets import token_urlsafe
from typing import cast
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import delete, event, func, insert, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.unitofwork import UOWTransaction

from app.actors.models import Actor, ActorRole, RestaurantProfile, RiderProfile
from app.auth.security import TokenSigner
from app.core.config import Settings
from app.core.geography import geography_point
from app.core.logging import application_logger
from app.core.resources import Resources
from app.dispatch.eligibility import OFFER_LIFETIME
from app.dispatch.models import AssignmentState, DeliveryAssignment, OfferStatus, RiderOffer
from app.dispatch.queue import Claim, claim_jobs, db_time
from app.dispatch.service import Result, process_claim
from app.dispatch.worker import run_claim, worker_loop
from app.locations.models import RiderLocation
from app.main import create_app
from app.orders.models import DispatchJob, Order, OrderEvent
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
                for model in (DeliveryAssignment, RiderOffer, OrderEvent, DispatchJob):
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
