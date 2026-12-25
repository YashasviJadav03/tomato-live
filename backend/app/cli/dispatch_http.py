"""Shared HTTP operations for local dispatch exercises."""

import asyncio
import hmac
import json
from collections.abc import Awaitable, Callable, Sequence
from time import time
from uuid import UUID, uuid4

from httpx import AsyncClient, Response

from app.dispatch.router import OffersResponse, OfferSummary
from app.evaluation.schemas import IssuedActor
from app.orders.policy import OrderStatus

CENTER = {"lat": 23.0225, "lng": 72.5714}


def require(response: Response, code: int, operation: str) -> Response:
    if response.status_code != code:
        raise RuntimeError(f"{operation} returned HTTP {response.status_code}, expected {code}")
    return response


def auth(actor: IssuedActor) -> dict[str, str]:
    return {"Authorization": f"Bearer {actor.token}"}


async def parallel[T, R](items: Sequence[T], send: Callable[[T], Awaitable[R]]) -> list[R]:
    slots = asyncio.Semaphore(12)

    async def limited(item: T) -> R:
        async with slots:
            return await send(item)

    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(limited(item)) for item in items]
    return [task.result() for task in tasks]


async def place(
    client: AsyncClient,
    customer: IssuedActor,
    restaurant: IssuedActor,
    *,
    destination: dict[str, float] | None = None,
) -> UUID:
    created = require(
        await client.post(
            "/api/orders",
            headers={
                **auth(customer),
                "Idempotency-Key": uuid4().hex,
            },
            json={
                "restaurant_id": str(restaurant.id),
                "delivery_location": CENTER if destination is None else destination,
                "total": 100,
            },
        ),
        201,
        "Create order",
    )
    return UUID(created.json()["id"])


def signed_payment(order_id: UUID, secret: bytes) -> tuple[bytes, str]:
    raw = json.dumps(
        {
            "id": uuid4().hex,
            "type": "payment.succeeded",
            "data": {"order_id": str(order_id), "amount": 100},
        }
    ).encode()
    stamp = str(int(time()))
    digest = hmac.digest(secret, stamp.encode() + b"." + raw, "sha256").hex()
    return raw, f"t={stamp},v1={digest}"


async def pay(client: AsyncClient, order_id: UUID, secret: bytes) -> None:
    raw, signature = signed_payment(order_id, secret)
    require(
        await client.post(
            "/api/payments/webhook",
            content=raw,
            headers={
                "X-Signature": signature,
            },
        ),
        200,
        "Pay order",
    )


async def restaurant_accept(client: AsyncClient, restaurant: IssuedActor, order_id: UUID) -> None:
    require(
        await client.post(
            f"/api/orders/{order_id}/status", headers=auth(restaurant), json={"status": "ACCEPTED"}
        ),
        200,
        "Accept order",
    )


async def prepare(
    client: AsyncClient, customer: IssuedActor, restaurant: IssuedActor, secret: bytes
) -> UUID:
    order_id = await place(client, customer, restaurant)
    await pay(client, order_id, secret)
    await restaurant_accept(client, restaurant, order_id)
    return order_id


async def ping(client: AsyncClient, rider: IssuedActor, offset: float) -> None:
    require(
        await client.post(
            f"/api/riders/{rider.id}/location",
            headers=auth(rider),
            json={**CENTER, "lng": CENTER["lng"] + offset},
        ),
        200,
        "Ping",
    )


async def go_ready(client: AsyncClient, restaurant: IssuedActor, order: UUID) -> None:
    require(
        await client.post(
            f"/api/orders/{order}/status", headers=auth(restaurant), json={"status": "READY"}
        ),
        200,
        "Mark READY",
    )


async def list_offers(client: AsyncClient, rider: IssuedActor) -> list[OfferSummary]:
    response = require(
        await client.get(f"/api/riders/{rider.id}/offers", headers=auth(rider)), 200, "List offers"
    )
    return OffersResponse.model_validate(response.json()).offers


async def offered_to(client: AsyncClient, rider: IssuedActor, order: UUID) -> bool:
    return any(item.order_id == order for item in await list_offers(client, rider))


async def send_acceptance(client: AsyncClient, rider: IssuedActor, offer: UUID) -> Response:
    return await client.post(f"/api/riders/{rider.id}/offers/{offer}/accept", headers=auth(rider))


async def set_rider_status(
    client: AsyncClient, rider: IssuedActor, order: UUID, status: OrderStatus
) -> None:
    require(
        await client.post(
            f"/api/orders/{order}/status", headers=auth(rider), json={"status": status}
        ),
        200,
        f"Mark {status}",
    )
