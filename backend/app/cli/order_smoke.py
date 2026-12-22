"""Exercise a single paid order against a loopback development API."""

import asyncio
import hmac
import json
import os
from time import time
from uuid import UUID, uuid4

from httpx import AsyncClient, Response
from sqlalchemy import select

from app.core.config import Settings
from app.core.resources import open_resources
from app.orders.models import DispatchJob


def check(label: str, response: Response, expected: int, error: str | None = None) -> None:
    print(f"{label} HTTP {response.status_code}")
    if response.status_code != expected:
        raise RuntimeError(f"{label} expected HTTP {expected}")
    if error is not None and response.json()["error"]["code"] != error:
        raise RuntimeError(f"{label} expected {error}")


async def main() -> None:
    settings = Settings.from_environment()
    secret = settings.payment_webhook_secret
    if secret is None or not secret.get_secret_value():
        raise SystemExit("Configure PAYMENT_WEBHOOK_SECRET in the local environment first.")
    if settings.postgres_host not in {"localhost", "127.0.0.1", "::1"}:
        raise SystemExit("This smoke test requires a loopback development database.")

    async with AsyncClient(
        base_url=f"http://127.0.0.1:{int(os.environ.get('API_PORT', '8000'))}",
        trust_env=False,
    ) as client:
        location = {"lat": 23.0225, "lng": 72.5714}
        actors = await client.post(
            "/api/eval/actors",
            json={
                "customers": 1,
                "restaurants": 1,
                "riders": 1,
                "rider_capacity": 2,
                "near": location,
            },
        )
        check("Generate actors", actors, 200)
        customer = actors.json()["customers"][0]
        restaurant = actors.json()["restaurants"][0]
        customer_headers = {"Authorization": f"Bearer {customer['token']}"}
        restaurant_headers = {"Authorization": f"Bearer {restaurant['token']}"}
        headers = {**customer_headers, "Idempotency-Key": f"smoke-{uuid4().hex}"}
        cart = {
            "restaurant_id": restaurant["id"],
            "delivery_location": location,
            "items": [{"name": "Paneer Tikka", "quantity": 2, "unit_price": 15000}],
        }
        order = await client.post("/api/orders", headers=headers, json=cart)
        check("Create order", order, 201)
        snapshot = order.json()
        order_id = snapshot["id"]
        replay = await client.post("/api/orders", headers=headers, json=cart)
        check("Replay creation", replay, 201)
        if replay.json() != snapshot or snapshot["status"] != "PLACED":
            raise RuntimeError("Creation response did not replay the original PLACED snapshot")

        path = f"/api/orders/{order_id}"
        accept = {"status": "ACCEPTED"}
        check(
            "Accept before payment",
            await client.post(
                f"{path}/status",
                headers=restaurant_headers,
                json=accept,
            ),
            409,
            "PAYMENT_REQUIRED",
        )

        raw = json.dumps(
            {
                "id": f"evt_smoke_{uuid4().hex}",
                "type": "payment.succeeded",
                "data": {"order_id": order_id, "amount": snapshot["total"]},
            }
        ).encode()
        stamp = str(int(time()))
        signature = hmac.digest(
            secret.get_secret_value().encode(), stamp.encode() + b"." + raw, "sha256"
        ).hex()
        signed_headers = {
            "X-Signature": f"t={stamp},v1={signature}",
            "Content-Type": "application/json",
        }
        check(
            "Apply payment",
            await client.post(
                "/api/payments/webhook",
                content=raw,
                headers=signed_headers,
            ),
            200,
        )
        check(
            "Replay payment",
            await client.post(
                "/api/payments/webhook",
                content=raw,
                headers=signed_headers,
            ),
            409,
            "PAYMENT_EVENT_REPLAYED",
        )
        check(
            "Accept paid order",
            await client.post(
                f"{path}/status",
                headers=restaurant_headers,
                json=accept,
            ),
            200,
        )
        check(
            "Mark READY",
            await client.post(
                f"{path}/status",
                headers=restaurant_headers,
                json={"status": "READY"},
            ),
            200,
        )
        current = await client.get(path, headers=customer_headers)
        check("Read order", current, 200)
        state = current.json()
        if state["status"] != "READY" or state["payment_status"] != "SUCCEEDED":
            raise RuntimeError("Expected READY and SUCCEEDED")

    async with open_resources(settings) as resources, resources.sessions() as session:
        jobs = list(
            await session.scalars(
                select(DispatchJob.state).where(DispatchJob.order_id == UUID(order_id))
            )
        )
    if len(jobs) != 1 or jobs[0] not in {"PENDING", "LEASED"}:
        raise RuntimeError("Expected exactly one recoverable dispatch job")
    print(f"Order {order_id} READY / SUCCEEDED with one {jobs[0]} dispatch job")


if __name__ == "__main__":
    asyncio.run(main())
