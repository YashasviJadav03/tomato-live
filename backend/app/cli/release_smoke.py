"""Verify an authorized evaluator deployment over HTTPS without database access."""

import argparse
import asyncio
import json
import os
import ssl
import sys
from typing import TypedDict
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from httpx import AsyncClient

from app.cli.dispatch_http import (
    auth,
    go_ready,
    list_offers,
    require,
    restaurant_accept,
    send_acceptance,
    set_rider_status,
    signed_payment,
)
from app.cli.order_smoke import check
from app.cli.simulator import LOOPBACK
from app.cli.tracking_exercise import stream
from app.cli.tracking_http import Event, matching
from app.evaluation.schemas import EvaluationResponse, IssuedActor
from app.orders.policy import OrderStatus
from app.support.schemas import Answer

# Keep smoke traffic well outside the standard simulator's dispatch radius.
NEAR = {"lat": 23.35, "lng": 72.87}
ROUTES = (
    ("post", "/api/eval/actors"),
    ("post", "/api/orders"),
    ("post", "/api/orders/{id}/status"),
    ("post", "/api/riders/{id}/location"),
    ("get", "/api/riders/{id}/offers"),
    ("post", "/api/riders/{id}/offers/{offerId}/accept"),
    ("get", "/api/orders/{id}"),
    ("get", "/api/orders/{id}/track"),
    ("post", "/api/payments/webhook"),
    ("post", "/api/support/ask"),
)


class SupportObservation(TypedDict):
    mode: str
    latency_ms: int


class SmokeResult(TypedDict):
    delivered: int
    offer_visible_seconds_from_first_poll: float
    reassignment: bool
    capacity_released: bool
    eta_seconds: list[int]
    reconnected: bool
    support: list[SupportObservation]


def verify_target(url: str, allow_remote: bool, ca_file: str | None) -> None:
    target = urlsplit(url)
    if (
        target.scheme != "https"
        or not target.hostname
        or target.username is not None
        or target.path not in {"", "/"}
        or target.query
        or target.fragment
    ):
        raise ValueError("Provide an HTTPS origin")
    if target.hostname not in LOOPBACK and (not allow_remote or ca_file is not None):
        raise ValueError(
            "Remote verification requires authorization and a publicly trusted certificate"
        )


async def verify_metadata(client: AsyncClient, expected: str | None) -> str:
    live = require(await client.get("/health/live"), 200, "Liveness")
    revision = live.headers["X-Tomato-Revision"]
    if expected is not None and revision != expected:
        raise RuntimeError("The server revision differs from the requested release")
    require(await client.get("/health/ready"), 200, "Readiness")
    require(await client.get("/docs"), 200, "Swagger")
    paths = require(await client.get("/openapi.json"), 200, "OpenAPI").json()["paths"]
    if any(method not in paths.get(path, {}) for method, path in ROUTES):
        raise RuntimeError("The OpenAPI contract is missing an evaluator route")
    return revision


async def find_offer(client: AsyncClient, rider: IssuedActor, order: UUID) -> UUID:
    async with asyncio.timeout(20):
        while True:
            for offer in await list_offers(client, rider):
                if offer.order_id == order:
                    return offer.offer_id
            await asyncio.sleep(0.25)


async def checkout(
    client: AsyncClient, owner: IssuedActor, restaurant: IssuedActor, secret: bytes
) -> UUID:
    headers = {**auth(owner), "Idempotency-Key": uuid4().hex}
    cart = {"restaurant_id": str(restaurant.id), "delivery_location": NEAR, "total": 100}
    created = require(
        await client.post("/api/orders", headers=headers, json=cart), 201, "Create"
    ).json()
    order = UUID(created["id"])
    assert created["status"] == "PLACED" and created["total"] == 100
    replay = require(await client.post("/api/orders", headers=headers, json=cart), 201, "Replay")
    assert replay.json() == created
    check(
        "Unpaid acceptance",
        await client.post(
            f"/api/orders/{order}/status", headers=auth(restaurant), json={"status": "ACCEPTED"}
        ),
        409,
        "PAYMENT_REQUIRED",
    )
    raw, signature = signed_payment(order, secret)
    path = "/api/payments/webhook"
    forged = signature[:-1] + ("0" if signature[-1] != "0" else "1")
    check(
        "Forged webhook",
        await client.post(path, headers={"X-Signature": forged}, content=raw),
        401,
        "INVALID_PAYMENT_SIGNATURE",
    )
    signed = {"X-Signature": signature}
    check("Signed payment", await client.post(path, headers=signed, content=raw), 200)
    check(
        "Payment replay",
        await client.post(path, headers=signed, content=raw),
        409,
        "PAYMENT_EVENT_REPLAYED",
    )
    return order


async def support(
    client: AsyncClient, owner: IssuedActor, order: UUID, question: str, snapshot: Event
) -> SupportObservation:
    started = asyncio.get_running_loop().time()
    response = require(
        await client.post(
            "/api/support/ask",
            headers=auth(owner),
            json={"order_id": str(order), "question": question},
        ),
        200,
        "Grounded support",
    )
    latency_ms = round((asyncio.get_running_loop().time() - started) * 1000)
    answer = Answer.model_validate(response.json())
    assert answer.grounded and answer.order_id == order and answer.tools_used
    assert answer.status == snapshot.data["status"]
    assert answer.order_version == snapshot.data["order_version"]
    assert answer.eta_seconds == snapshot.data["eta_seconds"]
    return {"mode": answer.response_mode, "latency_ms": latency_ms}


async def lifecycle(client: AsyncClient, secret: bytes) -> SmokeResult:
    provisioned = require(
        await client.post(
            "/api/eval/actors",
            json={"riders": 2, "restaurants": 1, "customers": 2, "near": NEAR, "rider_capacity": 1},
        ),
        200,
        "Provision actors",
    ).json()
    for role in ("riders", "restaurants", "customers"):
        expected = {"id", "token", "capacity"} if role == "riders" else {"id", "token"}
        assert all(set(actor) == expected for actor in provisioned[role])
    actors = EvaluationResponse.model_validate(provisioned)
    first, replacement = actors.riders
    assert first.capacity == replacement.capacity == 1
    owner, stranger = actors.customers
    (restaurant,) = actors.restaurants
    order = await checkout(client, owner, restaurant, secret)
    route = f"/api/orders/{order}"
    require(await client.get(route, headers=auth(stranger)), 404, "Foreign order")
    require(await client.get(f"{route}/track", headers=auth(stranger)), 404, "Foreign stream")
    require(
        await client.post(
            "/api/support/ask",
            headers=auth(stranger),
            json={"order_id": str(order), "question": "Where is my order?"},
        ),
        404,
        "Foreign support",
    )
    await restaurant_accept(client, restaurant, order)
    # Use synthetic coordinates near this test's restaurant, separate from evaluator riders.
    rider_path = f"/api/riders/{first.id}/location"
    require(await client.post(rider_path, headers=auth(first), json=NEAR), 200, "Initial GPS")
    await go_ready(client, restaurant, order)
    offer = await find_offer(client, first, order)
    loop = asyncio.get_running_loop()
    observed = loop.time()
    async with asyncio.timeout(38):
        while True:
            if all(item.offer_id != offer for item in await list_offers(client, first)):
                break
            await asyncio.sleep(0.35)
    visible_seconds = round(loop.time() - observed, 2)
    assert 27 <= visible_seconds <= 34
    check("Late acceptance", await send_acceptance(client, first, offer), 409, "OFFER_EXPIRED")
    replacement_path = f"/api/riders/{replacement.id}/location"

    async def move(offset: float) -> None:
        require(
            await client.post(
                replacement_path,
                headers=auth(replacement),
                json={**NEAR, "lng": NEAR["lng"] + offset},
            ),
            200,
            "GPS",
        )

    await move(0.02)
    new = await find_offer(client, replacement, order)
    accepted = require(await send_acceptance(client, replacement, new), 200, "Assign").json()
    duplicate = require(
        await send_acceptance(client, replacement, new), 200, "Repeat assign"
    ).json()
    assert accepted["assignment_id"] == duplicate["assignment_id"]

    async with stream(client, owner, order) as events:
        before = await matching(events, lambda e: e.kind == "snapshot")
        assert before.data["rider_id"] == str(replacement.id)
        cursor = before.data["order_version"]
        where = await support(client, owner, order, "Where is my order?", before)
        await move(0.005)
        moved = await matching(events, lambda e: e.kind == "location")
        assert moved.data["location_revision"] > before.data["location_revision"]
        assert moved.data["eta_seconds"] < before.data["eta_seconds"]
        late = await support(client, owner, order, "Why is it late?", moved)
        await set_rider_status(client, replacement, order, OrderStatus.PICKED_UP)
    async with stream(client, owner, order, cursor) as events:
        replay = await matching(
            events, lambda e: e.kind == "status" and e.data["status"] == "PICKED_UP"
        )
        assert replay.version is not None and replay.version > cursor
        await set_rider_status(client, replacement, order, OrderStatus.DELIVERED)
        terminal = await matching(
            events, lambda e: e.data["status"] == "DELIVERED" and e.kind == "snapshot"
        )
        assert terminal.data["eta_seconds"] == 0 and terminal.data["location"] is None
    route_plan = require(
        await client.get(f"/api/riders/{replacement.id}/route", headers=auth(replacement)),
        200,
        "Empty route after delivery",
    ).json()
    assert route_plan["classification"] == "EMPTY" and not route_plan["stops"]
    order_result = require(
        await client.get(route, headers=auth(owner)), 200, "Read final order"
    ).json()
    assert order_result["id"] == str(order) and order_result["status"] == "DELIVERED"
    assert order_result["total"] == 100
    return {
        "delivered": 1,
        "offer_visible_seconds_from_first_poll": visible_seconds,
        "reassignment": True,
        "capacity_released": True,
        "eta_seconds": [before.data["eta_seconds"], moved.data["eta_seconds"], 0],
        "reconnected": True,
        "support": [where, late],
    }


async def run(url: str, ca_file: str | None, expected: str | None, require_provider: bool) -> None:
    secret = os.getenv("PAYMENT_WEBHOOK_SECRET")
    if not secret:
        raise ValueError("Set the authorized webhook secret in the process environment")
    tls = ssl.create_default_context(cafile=ca_file)
    async with (
        asyncio.timeout(110),
        AsyncClient(base_url=url, verify=tls, trust_env=False, timeout=25) as client,
    ):
        revision = await verify_metadata(client, expected)
        result = await lifecycle(client, secret.encode())
        if require_provider and any(item["mode"] != "llm_tools" for item in result["support"]):
            raise RuntimeError("A support response did not use live model tools")
        print(json.dumps({"revision": revision, **result}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--ca-file", help="Trust a local Compose test CA")
    parser.add_argument("--revision")
    parser.add_argument("--allow-remote", action="store_true")
    parser.add_argument("--require-provider", action="store_true")
    args = parser.parse_args()
    try:
        verify_target(args.url, args.allow_remote, args.ca_file)
        asyncio.run(run(args.url, args.ca_file, args.revision, args.require_provider))
    except (ValueError, RuntimeError) as exc:
        # Status errors from the exercise have fixed messages. Schema errors may include secrets.
        if type(exc) in (RuntimeError, ValueError):
            print(str(exc), file=sys.stderr)
        else:
            print(type(exc).__name__, file=sys.stderr)
        raise SystemExit(1) from None
