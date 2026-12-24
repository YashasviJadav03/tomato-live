import asyncio
import hmac
import json
import os
from collections.abc import AsyncIterator, Awaitable, Sequence
from dataclasses import dataclass
from io import StringIO
from secrets import token_urlsafe
from time import time
from typing import cast
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from pydantic import SecretStr
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import delete, event, func, select, text
from sqlalchemy.orm import InstrumentedAttribute, Session
from sqlalchemy.orm.unitofwork import UOWTransaction

from app.actors.models import Actor, ActorRole
from app.auth.passwords import hash_password
from app.core.config import Settings
from app.core.logging import application_logger
from app.core.resources import Resources
from app.main import create_app
from app.orders.models import (
    DispatchJob,
    Order,
    OrderEvent,
    OrderIdempotency,
    OrderItem,
    OrderStatusHistory,
)
from app.payments.models import PaymentEvent
from app.support.provider import Intent, OpenAICompatible
from app.support.tools import ToolContext

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
    pytest.mark.skipif(
        os.environ.get("TOMATO_RUN_INTEGRATION") != "1",
        reason="requires migrated PostgreSQL/PostGIS and Redis",
    ),
]

DEPENDENTS = (
    DispatchJob.order_id,
    OrderEvent.order_id,
    OrderStatusHistory.order_id,
    OrderItem.order_id,
    OrderIdempotency.order_id,
    PaymentEvent.order_id,
)


@dataclass
class Scenario:
    app: FastAPI
    client: AsyncClient
    resources: Resources
    secret: bytes
    logs: StringIO
    ids: dict[str, UUID]
    tokens: dict[str, str]

    def auth(self, who: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.tokens[who]}"}

    def order_body(self, **changes: object) -> dict[str, object]:
        return {
            "restaurant_id": str(self.ids["restaurant"]),
            "total": 30000,
            "delivery_location": {"lat": 23.0225, "lng": 72.5714},
            **changes,
        }

    async def create(self, key: str, who: str = "customer", **changes: object) -> Response:
        return await self.client.post(
            "/api/orders",
            json=self.order_body(**changes),
            headers={**self.auth(who), "Idempotency-Key": key},
        )

    async def move(
        self, order_id: str, status: str, who: str = "restaurant", **changes: object
    ) -> Response:
        return await self.client.post(
            f"/api/orders/{order_id}/status",
            json={"status": status, **changes},
            headers=self.auth(who),
        )

    async def payment(
        self,
        order_id: str,
        event_id: str,
        *,
        amount: object = 30000,
        kind: str = "payment.succeeded",
        delta: int = 0,
        whitespace: bool = False,
    ) -> Response:
        body = json.dumps(
            {"data": {"amount": amount, "order_id": order_id}, "type": kind, "id": event_id},
            indent=2 if whitespace else None,
        ).encode()
        return await self.client.post(
            "/api/payments/webhook",
            content=body,
            headers={"X-Signature": self.signature(body, delta)},
        )

    def signature(self, body: bytes, delta: int = 0) -> str:
        stamp = str(int(time()) + delta)
        digest = hmac.digest(self.secret, stamp.encode() + b"." + body, "sha256").hex()
        return f"t={stamp},v1={digest}"


@pytest_asyncio.fixture
async def scenario() -> AsyncIterator[Scenario]:
    secret = token_urlsafe(40)
    jwt_secret = SecretStr(token_urlsafe(40))
    settings = Settings.from_environment().model_copy(
        update={
            "enable_eval_actors": True,
            "support_provider": "disabled",
            "jwt_secret": jwt_secret,
            "payment_webhook_secret": SecretStr(secret),
            "payment_webhook_tolerance_seconds": 300,
        }
    )
    logs = StringIO()
    app = create_app(settings, logger=application_logger(logs))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://local.test") as client,
    ):
        resources = cast(Resources, app.state.resources)
        response = await client.post(
            "/api/eval/actors",
            json={
                "riders": 1,
                "restaurants": 2,
                "customers": 2,
                "near": {"lat": 23.0225, "lng": 72.5714},
                "rider_capacity": 2,
            },
        )
        assert response.status_code == 200
        batch = response.json()
        actors = {
            "customer": batch["customers"][0],
            "other_customer": batch["customers"][1],
            "restaurant": batch["restaurants"][0],
            "other_restaurant": batch["restaurants"][1],
            "rider": batch["riders"][0],
        }
        ids = {role: UUID(record["id"]) for role, record in actors.items()}
        tokens = {role: str(record["token"]) for role, record in actors.items()}
        try:
            yield Scenario(app, client, resources, secret.encode(), logs, ids, tokens)
        finally:
            async with resources.sessions.begin() as session:
                orders = list(
                    await session.scalars(
                        select(Order.id).where(Order.customer_id.in_(ids.values()))
                    )
                )
                if orders:
                    for column in DEPENDENTS:
                        await session.execute(delete(column.class_).where(column.in_(orders)))
                    await session.execute(delete(Order).where(Order.id.in_(orders)))
                await session.execute(delete(Actor).where(Actor.id.in_(ids.values())))


async def count_rows(scenario: Scenario, column: InstrumentedAttribute[UUID], value: str) -> int:
    async with scenario.resources.sessions() as session:
        count = await session.scalar(
            select(func.count()).select_from(column.class_).where(column == UUID(value))
        )
        return int(count or 0)


async def new_order(scenario: Scenario) -> str:
    response = await scenario.create(uuid4().hex)
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def code(response: Response) -> str:
    return str(response.json()["error"]["code"])


async def test_itemized_reads_ownership_and_checkout_retry(scenario: Scenario) -> None:
    items = [{"name": "Paneer Tikka", "quantity": 2, "unit_price": 15000}]
    first = await scenario.create("lifecycle", items=items)
    assert first.status_code == 201, first.text
    original = first.json()
    order_id = original["id"]
    assert original["total"] == 30000 and original["status"] == "PLACED"
    headers = scenario.auth("customer")
    get_path = f"/api/orders/{order_id}"
    order = (await scenario.client.get(get_path, headers=headers)).json()
    assert order["items"] == items and order["delivery_location"] == {
        "lat": 23.0225,
        "lng": 72.5714,
    }
    for role, expected in [("other_customer", 404), ("other_restaurant", 404), ("rider", 404)]:
        result = await scenario.client.get(get_path, headers=scenario.auth(role))
        assert result.status_code == expected
        assert (await scenario.move(order_id, "ACCEPTED", role)).status_code == expected
    assert (await scenario.client.get(get_path)).status_code == 401
    assert (await scenario.move(order_id, "ACCEPTED", "customer")).status_code == 403
    assert code(await scenario.move(order_id, "ACCEPTED")) == "PAYMENT_REQUIRED"
    assert (
        await scenario.payment(order_id, "evt_" + uuid4().hex, whitespace=True)
    ).status_code == 200
    assert (await scenario.move(order_id, "ACCEPTED")).status_code == 200
    ready = await scenario.move(order_id, "READY")
    assert ready.status_code == 200 and ready.json()["ready_at"] is not None
    assert code(await scenario.move(order_id, "READY")) == "INVALID_ORDER_TRANSITION"
    assert (await scenario.move(order_id, "PICKED_UP", "rider")).status_code == 404
    replay = await scenario.create("lifecycle", items=items, total=None)
    assert replay.status_code == 201 and replay.json() == original
    assert code(await scenario.create("lifecycle", total=60000)) == "IDEMPOTENCY_CONFLICT"
    assert (await scenario.create("lifecycle", "other_customer")).status_code == 201
    assert await count_rows(scenario, DispatchJob.order_id, order_id) == 1
    async with scenario.resources.sessions() as session:
        history = (
            await session.scalars(
                select(OrderStatusHistory)
                .where(OrderStatusHistory.order_id == UUID(order_id))
                .order_by(OrderStatusHistory.version)
            )
        ).all()
        assert [(h.version, h.previous_status, h.new_status, h.actor_id) for h in history] == [
            (1, None, "PLACED", scenario.ids["customer"]),
            (3, "PLACED", "ACCEPTED", scenario.ids["restaurant"]),
            (4, "ACCEPTED", "READY", scenario.ids["restaurant"]),
        ]
        events = (
            await session.scalars(
                select(OrderEvent.event_type)
                .where(OrderEvent.order_id == UUID(order_id))
                .order_by(OrderEvent.version)
            )
        ).all()
        assert events == [
            "order.placed",
            "payment.succeeded",
            "order.status_changed",
            "order.status_changed",
        ]


async def test_admin_reads_operational_data_without_customer_location(scenario: Scenario) -> None:
    order_id = await new_order(scenario)
    actor_id = uuid4()
    scenario.ids["admin"] = actor_id
    email, password = f"{actor_id.hex}@example.com", token_urlsafe(24)
    async with scenario.resources.sessions.begin() as session:
        session.add(
            Actor(
                id=actor_id,
                role=ActorRole.ADMIN,
                email=email,
                password_hash=await hash_password(password),
            )
        )
    login = await scenario.client.post(
        "/api/auth/login", json={"email": email, "password": password}
    )
    assert login.status_code == 200
    scenario.tokens["admin"] = login.json()["access_token"]
    result = await scenario.client.get(f"/api/orders/{order_id}", headers=scenario.auth("admin"))
    assert result.status_code == 200 and result.json()["id"] == order_id
    assert "delivery_location" not in result.json()
    delay = await scenario.client.get(
        f"/api/admin/orders/{order_id}/delay", headers=scenario.auth("admin")
    )
    assert delay.status_code == 200
    assert delay.json()["reason"] == "PAYMENT_PENDING"
    assert "delivery_location" not in delay.text
    assert (
        await scenario.client.post(
            "/api/support/ask",
            json={"order_id": order_id, "question": "Where?"},
            headers=scenario.auth("admin"),
        )
    ).status_code == 403
    assert (await scenario.move(order_id, "ACCEPTED", "admin")).status_code == 403


async def test_invalid_creation_does_not_consume_key(scenario: Scenario) -> None:
    assert (
        await scenario.client.post(
            "/api/orders", json=scenario.order_body(), headers=scenario.auth("customer")
        )
    ).status_code == 422
    for bad in ("", " ", "x" * 129):
        assert (await scenario.create(bad)).status_code == 422
    assert (await scenario.create("bad", "restaurant")).status_code == 403
    assert (
        await scenario.create("bad", delivery_location={"lat": 91, "lng": 0})
    ).status_code == 422
    for actor_id in (uuid4(), scenario.ids["customer"]):
        assert (await scenario.create("retry", restaurant_id=str(actor_id))).status_code == 404
    async with scenario.resources.sessions.begin() as session:
        actor = await session.get_one(Actor, scenario.ids["other_restaurant"])
        actor.is_active = False
    assert (
        await scenario.create("retry", restaurant_id=str(scenario.ids["other_restaurant"]))
    ).status_code == 404
    assert (await scenario.create("retry")).status_code == 201


async def test_cancellation_and_late_payment_remains_terminal(scenario: Scenario) -> None:
    order_id = await new_order(scenario)
    result = await scenario.move(order_id, "CANCELLED", "customer")
    assert result.status_code == 200 and result.json()["cancelled_at"] is not None
    payment = await scenario.payment(order_id, uuid4().hex)
    assert payment.status_code == 200 and payment.json()["refund_review_required"]
    order = (
        await scenario.client.get(f"/api/orders/{order_id}", headers=scenario.auth("customer"))
    ).json()
    assert order["status"] == "CANCELLED" and order["payment_status"] == "SUCCEEDED"
    assert code(await scenario.move(order_id, "ACCEPTED")) == "INVALID_ORDER_TRANSITION"
    assert not await count_rows(scenario, DispatchJob.order_id, order_id)

    other = await new_order(scenario)
    assert (await scenario.payment(other, uuid4().hex)).status_code == 200
    assert (await scenario.move(other, "ACCEPTED")).status_code == 200
    assert (
        await scenario.move(other, "CANCELLED", "customer", reason="Changed mind")
    ).status_code == 403
    assert (await scenario.move(other, "CANCELLED")).status_code == 422
    cancelled = await scenario.move(other, "CANCELLED", reason="Item unavailable")
    assert cancelled.status_code == 200 and cancelled.json()["refund_review_required"]


async def test_signature_and_schema_errors_do_not_consume_event_id(scenario: Scenario) -> None:
    order_id = await new_order(scenario)
    event_id = uuid4().hex
    raw = json.dumps(
        {
            "id": event_id,
            "type": "payment.succeeded",
            "data": {"order_id": order_id, "amount": 30000},
        }
    ).encode()
    signed = scenario.signature(raw)
    secret = scenario.secret.decode()
    errors = [
        await scenario.client.post("/api/payments/webhook", content=raw),
        await scenario.client.post(
            "/api/payments/webhook", content=raw, headers={"X-Signature": "bad"}
        ),
        await scenario.client.post(
            "/api/payments/webhook", content=raw + b" ", headers={"X-Signature": signed}
        ),
        await scenario.client.post(
            "/api/payments/webhook", content=raw, headers=[("X-Signature", signed)] * 2
        ),
        await scenario.payment(order_id, event_id, delta=-600),
        await scenario.payment(order_id, event_id, delta=600),
    ]
    for response in errors:
        assert response.status_code == 401 and code(response) == "INVALID_PAYMENT_SIGNATURE"
        assert secret not in response.text and signed not in response.text
    large = await scenario.client.post(
        "/api/payments/webhook",
        content=b"x" * 16385,
        headers={"X-Signature": signed},
    )
    assert large.status_code == 413
    assert (await scenario.payment(order_id, event_id, kind="payment.other")).status_code == 422
    for value in (True, 30000.0, -1, 0):
        assert (await scenario.payment(order_id, event_id, amount=value)).status_code == 422
    mismatch = await scenario.payment(order_id, event_id, amount=29999)
    assert mismatch.status_code == 409 and code(mismatch) == "PAYMENT_AMOUNT_MISMATCH"
    assert not await count_rows(scenario, PaymentEvent.order_id, order_id)
    assert (
        await scenario.client.post(
            "/api/payments/webhook", content=raw, headers={"X-Signature": signed}
        )
    ).status_code == 200
    assert code(await scenario.payment(order_id, event_id)) == "PAYMENT_EVENT_REPLAYED"
    assert code(await scenario.payment(order_id, uuid4().hex)) == "ORDER_ALREADY_PAID"
    other = await new_order(scenario)
    assert code(await scenario.payment(other, event_id)) == "PAYMENT_EVENT_REPLAYED"
    assert not await count_rows(scenario, PaymentEvent.order_id, other)
    assert secret not in scenario.logs.getvalue() and signed not in scenario.logs.getvalue()


async def locked_race(
    scenario: Scenario,
    column: InstrumentedAttribute[UUID],
    target: UUID | tuple[UUID, ...],
    calls: Sequence[Awaitable[Response]],
) -> list[Response]:
    """Release a lock only after PostgreSQL reports at least two blocked request sessions."""
    gate = asyncio.Barrier(len(calls) + 1)

    async def arrive(call: Awaitable[Response]) -> Response:
        await gate.wait()
        return await call

    async with asyncio.timeout(25), asyncio.TaskGroup() as group:
        async with (
            scenario.resources.sessions.begin() as locker,
            scenario.resources.sessions() as monitor,
        ):
            targets = (target,) if isinstance(target, UUID) else target
            await locker.execute(
                select(column).where(column.in_(targets)).order_by(column).with_for_update()
            )
            blocker = await locker.scalar(select(func.pg_backend_pid()))
            await monitor.connection()
            tasks = [group.create_task(arrive(call)) for call in calls]
            await gate.wait()
            while True:
                await monitor.execute(select(func.pg_stat_clear_snapshot()))
                waiting = await monitor.scalar(
                    text(
                        "WITH RECURSIVE waiting(pid) AS (SELECT CAST(:blocker AS integer) UNION "
                        "SELECT activity.pid FROM pg_stat_activity AS activity JOIN waiting "
                        "ON waiting.pid = ANY(pg_blocking_pids(activity.pid))) "
                        "SELECT count(*) - 1 FROM waiting"
                    ),
                    {"blocker": blocker},
                )
                if waiting is not None and waiting >= 2:
                    break
                await asyncio.sleep(0.01)
    return [task.result() for task in tasks]


async def test_20_concurrent_identical_creates(scenario: Scenario) -> None:
    responses = await locked_race(
        scenario, Actor.id, scenario.ids["customer"], [scenario.create("same") for _ in range(20)]
    )
    assert [r.status_code for r in responses] == [201] * 20
    original = responses[0].json()
    assert all(r.json() == original for r in responses)
    for column in (OrderIdempotency.order_id, OrderStatusHistory.order_id, OrderEvent.order_id):
        assert await count_rows(scenario, column, original["id"]) == 1
    assert await count_rows(scenario, Order.customer_id, str(scenario.ids["customer"])) == 1


async def test_concurrent_conflicting_creates(scenario: Scenario) -> None:
    responses = await locked_race(
        scenario,
        Actor.id,
        scenario.ids["customer"],
        [scenario.create("conflict", total=10000 + amount) for amount in range(6)],
    )
    assert sorted(r.status_code for r in responses) == [201, 409, 409, 409, 409, 409]
    winning = next(r.json() for r in responses if r.status_code == 201)
    assert all(code(r) == "IDEMPOTENCY_CONFLICT" for r in responses if r.status_code == 409)
    assert (await scenario.create("conflict", total=winning["total"])).json() == winning
    assert await count_rows(scenario, Order.customer_id, str(scenario.ids["customer"])) == 1


@pytest.mark.parametrize(("concurrency", "same_event"), [(20, True), (8, False)])
async def test_concurrent_payments(scenario: Scenario, concurrency: int, same_event: bool) -> None:
    order_id = await new_order(scenario)
    repeated = uuid4().hex
    responses = await locked_race(
        scenario,
        Order.id,
        UUID(order_id),
        [
            scenario.payment(order_id, repeated if same_event else uuid4().hex)
            for _ in range(concurrency)
        ],
    )
    assert sorted(r.status_code for r in responses) == [200] + [409] * (concurrency - 1)
    rejected = "PAYMENT_EVENT_REPLAYED" if same_event else "ORDER_ALREADY_PAID"
    assert all(code(r) == rejected for r in responses if r.status_code == 409)
    assert await count_rows(scenario, PaymentEvent.order_id, order_id) == 1
    assert await count_rows(scenario, OrderEvent.order_id, order_id) == 2


async def test_concurrent_ready_has_one_job(scenario: Scenario) -> None:
    order_id = await new_order(scenario)
    assert (await scenario.payment(order_id, uuid4().hex)).status_code == 200
    assert (await scenario.move(order_id, "ACCEPTED")).status_code == 200
    results = await locked_race(
        scenario,
        Order.id,
        UUID(order_id),
        [scenario.move(order_id, "READY") for _ in range(8)],
    )
    assert sorted(r.status_code for r in results) == [200] + [409] * 7
    assert await count_rows(scenario, DispatchJob.order_id, order_id) == 1
    assert await count_rows(scenario, OrderStatusHistory.order_id, order_id) == 3
    assert await count_rows(scenario, OrderEvent.order_id, order_id) == 4


async def test_payment_acceptance_and_cancellation_serialize(scenario: Scenario) -> None:
    order_id = await new_order(scenario)
    paid, accepted = await locked_race(
        scenario,
        Order.id,
        UUID(order_id),
        [scenario.payment(order_id, uuid4().hex), scenario.move(order_id, "ACCEPTED")],
    )
    assert paid.status_code == 200
    if accepted.status_code == 409:
        assert code(accepted) == "PAYMENT_REQUIRED"
    else:
        assert accepted.status_code == 200 and accepted.json()["payment_status"] == "SUCCEEDED"

    other = await new_order(scenario)
    assert (await scenario.payment(other, uuid4().hex)).status_code == 200
    cancelled, accepted = await locked_race(
        scenario,
        Order.id,
        UUID(other),
        [scenario.move(other, "CANCELLED", "customer"), scenario.move(other, "ACCEPTED")],
    )
    assert (cancelled.status_code, accepted.status_code) in {(200, 409), (403, 200)}
    result = (
        await scenario.client.get(f"/api/orders/{other}", headers=scenario.auth("customer"))
    ).json()
    assert result["status"] == ("CANCELLED" if cancelled.status_code == 200 else "ACCEPTED")
    assert result["refund_review_required"] == (cancelled.status_code == 200)


async def test_payment_and_cancellation_both_preserve_review_requirement(
    scenario: Scenario,
) -> None:
    order_id = await new_order(scenario)
    responses = await locked_race(
        scenario,
        Order.id,
        UUID(order_id),
        [scenario.payment(order_id, uuid4().hex), scenario.move(order_id, "CANCELLED", "customer")],
    )
    assert [r.status_code for r in responses] == [200, 200]
    result = (
        await scenario.client.get(f"/api/orders/{order_id}", headers=scenario.auth("customer"))
    ).json()
    assert result["status"] == "CANCELLED" and result["payment_status"] == "SUCCEEDED"
    assert result["refund_review_required"] is True
    assert await count_rows(scenario, PaymentEvent.order_id, order_id) == 1


async def test_write_failures_roll_back_reservation_payment_and_dispatch(
    scenario: Scenario,
) -> None:
    def inject_failure(session: Session, flush_context: UOWTransaction) -> None:
        for row in session.new:
            if (
                isinstance(row, DispatchJob)
                or isinstance(row, Order)
                or isinstance(row, OrderEvent)
                and row.event_type == "payment.succeeded"
            ):
                raise RuntimeError("Controlled transaction failure")

    event.listen(Session, "after_flush", inject_failure)
    try:
        assert (await scenario.create("reusable")).status_code == 500
    finally:
        event.remove(Session, "after_flush", inject_failure)
    assert (
        await count_rows(scenario, OrderIdempotency.customer_id, str(scenario.ids["customer"])) == 0
    )
    assert await count_rows(scenario, Order.customer_id, str(scenario.ids["customer"])) == 0
    created = await scenario.create("reusable")
    assert created.status_code == 201
    order_id = created.json()["id"]
    event_id = uuid4().hex

    event.listen(Session, "after_flush", inject_failure)
    try:
        assert (await scenario.payment(order_id, event_id)).status_code == 500
    finally:
        event.remove(Session, "after_flush", inject_failure)
    assert await count_rows(scenario, PaymentEvent.order_id, order_id) == 0
    assert await count_rows(scenario, OrderEvent.order_id, order_id) == 1
    assert code(await scenario.move(order_id, "ACCEPTED")) == "PAYMENT_REQUIRED"
    assert (await scenario.payment(order_id, event_id)).status_code == 200
    assert (await scenario.move(order_id, "ACCEPTED")).status_code == 200

    event.listen(Session, "after_flush", inject_failure)
    try:
        assert (await scenario.move(order_id, "READY")).status_code == 500
    finally:
        event.remove(Session, "after_flush", inject_failure)
    assert await count_rows(scenario, DispatchJob.order_id, order_id) == 0
    assert await count_rows(scenario, OrderEvent.order_id, order_id) == 3
    assert await count_rows(scenario, OrderStatusHistory.order_id, order_id) == 2
    assert (await scenario.move(order_id, "READY")).status_code == 200
    assert await count_rows(scenario, DispatchJob.order_id, order_id) == 1


async def test_same_provider_event_can_only_pay_one_order_in_cross_order_race(
    scenario: Scenario,
) -> None:
    first, second = await new_order(scenario), await new_order(scenario)
    event_id = uuid4().hex
    responses = await locked_race(
        scenario,
        Order.id,
        (UUID(first), UUID(second)),
        [scenario.payment(first, event_id), scenario.payment(second, event_id)],
    )
    assert sorted(response.status_code for response in responses) == [200, 409]
    assert (
        code(next(response for response in responses if response.status_code == 409))
        == "PAYMENT_EVENT_REPLAYED"
    )
    counts = [
        await count_rows(scenario, PaymentEvent.order_id, order_id) for order_id in (first, second)
    ]
    assert sorted(counts) == [0, 1]
    async with scenario.resources.sessions() as session:
        payments = await session.scalars(
            select(Order.payment_status).where(Order.id.in_((UUID(first), UUID(second))))
        )
        assert sorted(payments) == ["PENDING", "SUCCEEDED"]


async def test_support_owned_order_and_lifecycle(scenario: Scenario) -> None:
    order_id = await new_order(scenario)
    endpoint = "/api/support/ask"
    body = {"order_id": order_id, "question": "Why is my order late?"}
    assert (await scenario.client.post(endpoint, json=body)).status_code == 401
    assert (
        await scenario.client.post(endpoint, json=body, headers=scenario.auth("restaurant"))
    ).status_code == 403
    assert (
        await scenario.client.post(endpoint, json=body, headers=scenario.auth("other_customer"))
    ).status_code == 404
    assert (
        await scenario.client.post(
            endpoint, json={**body, "order_id": "invalid"}, headers=scenario.auth("customer")
        )
    ).status_code == 422
    assert (
        await scenario.client.get(
            f"/api/admin/orders/{order_id}/delay", headers=scenario.auth("customer")
        )
    ).status_code == 403

    async def check(status: str, reason: str) -> None:
        result = await scenario.client.post(endpoint, json=body, headers=scenario.auth("customer"))
        assert result.status_code == 200, result.text
        payload = result.json()
        assert payload["grounded"] is True
        assert payload["status"] == status
        assert payload["delay_reason"] == reason
        assert payload["eta_seconds"] is None

    await check("PLACED", "PAYMENT_PENDING")
    assert (await scenario.payment(order_id, uuid4().hex)).status_code == 200
    await check("PLACED", "AWAITING_RESTAURANT_ACCEPTANCE")
    assert (await scenario.move(order_id, "ACCEPTED")).status_code == 200
    await check("ACCEPTED", "RESTAURANT_PREPARATION")
    assert (await scenario.move(order_id, "READY")).status_code == 200
    result = await scenario.client.post(
        endpoint, json={"question": "Where is my order?"}, headers=scenario.auth("customer")
    )
    assert result.status_code == 200
    assert result.json()["status"] == "READY"
    assert result.json()["order_id"] == order_id
    assert result.json()["delay_reason"] in ("DISPATCH_SEARCH", "HIGH_DEMAND")
    second = await new_order(scenario)
    assert second != order_id
    result = await scenario.client.post(
        endpoint, json={"question": "Where is my order?"}, headers=scenario.auth("customer")
    )
    assert result.json()["response_mode"] == "clarification"


async def test_support_provider_requires_ownership_and_redis_quota(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    order_id = await new_order(scenario)
    assert (await scenario.payment(order_id, uuid4().hex)).status_code == 200
    settings = cast(Settings, scenario.app.state.settings)
    scenario.app.state.settings = settings.model_copy(
        update={
            "support_provider": "openai_compatible",
            "support_api_key": SecretStr(token_urlsafe(20)),
            "rate_limit_support": 1,
        }
    )
    requests: list[UUID] = []

    async def select(self: OpenAICompatible, question: str, context: ToolContext) -> Intent:
        requests.append(context.order_id)
        context.invoke("get_order_details")
        events = cast(list[dict[str, str | None]], context.invoke("get_order_timeline")["events"])
        assert [(event["type"], event["status"]) for event in events] == [
            ("payment.succeeded", None),
            ("order.placed", "PLACED"),
        ]
        assert all(event["at"] and set(event) == {"type", "status", "at"} for event in events)
        return "status"

    monkeypatch.setattr(OpenAICompatible, "select", select)
    endpoint = "/api/support/ask"
    body = {"order_id": order_id, "question": "Where is my order?"}
    forbidden = await scenario.client.post(
        endpoint, json=body, headers=scenario.auth("other_customer")
    )
    assert forbidden.status_code == 404 and not requests
    granted = await scenario.client.post(endpoint, json=body, headers=scenario.auth("customer"))
    assert granted.status_code == 200 and granted.json()["response_mode"] == "llm_tools"
    limited = await scenario.client.post(endpoint, json=body, headers=scenario.auth("customer"))
    assert limited.status_code == 429 and limited.headers["Retry-After"]

    async def fail_eval(*args: object, **kwargs: object) -> int:
        raise RedisConnectionError("fixture outage")

    monkeypatch.setattr(scenario.resources.redis, "eval", fail_eval)
    fallback = await scenario.client.post(endpoint, json=body, headers=scenario.auth("customer"))
    assert fallback.status_code == 200
    assert fallback.json()["response_mode"] == "deterministic_fallback"
    assert requests == [UUID(order_id)]
