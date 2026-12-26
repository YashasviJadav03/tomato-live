"""Pay one synthetic browser-demo order against a loopback development API."""

import argparse
import asyncio
from uuid import UUID

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm import aliased

from app.actors.models import Actor
from app.cli.dispatch_http import pay
from app.core.config import Settings
from app.db.engine import make_engine
from app.orders.models import Order
from app.orders.policy import OrderStatus, PaymentStatus


async def run(order_id: UUID, port: int) -> None:
    settings = Settings.from_environment()
    secret = settings.payment_webhook_secret
    if settings.postgres_host not in {"127.0.0.1", "localhost", "::1"} or not secret:
        raise SystemExit("Use a loopback database and its configured local mock webhook secret.")

    engine = make_engine(settings)
    customer, restaurant = aliased(Actor), aliased(Actor)
    try:
        async with async_sessionmaker(engine)() as session:
            allowed = await session.scalar(
                select(Order.id)
                .join(customer, customer.id == Order.customer_id)
                .join(restaurant, restaurant.id == Order.restaurant_id)
                .where(
                    Order.id == order_id,
                    Order.status == OrderStatus.PLACED,
                    Order.payment_status == PaymentStatus.PENDING,
                    Order.total == 100,
                    customer.is_evaluation,
                    restaurant.is_evaluation,
                )
            )
        if allowed is None:
            raise SystemExit("Expected an unpaid 100-minor-unit synthetic browser-demo order.")
        async with AsyncClient(
            base_url=f"http://127.0.0.1:{port}", timeout=10, trust_env=False
        ) as client:
            await pay(client, order_id, secret.get_secret_value().encode())
        print("Synthetic payment accepted. Refresh the restaurant workspace.")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("order", type=UUID)
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    asyncio.run(run(args.order, args.port))
