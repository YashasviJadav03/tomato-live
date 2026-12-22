import asyncio
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, PositiveInt
from redis.asyncio import Redis

from app.core.config import Settings


class Notification(BaseModel):
    kind: Literal["order", "rider"]
    entity_id: UUID
    revision: PositiveInt


def channel_name(settings: Settings) -> str:
    return f"tomato:tracking:{settings.postgres_db}"


async def publish(redis: Redis, channel: str, messages: list[Notification], budget: float) -> None:
    async with asyncio.timeout(budget), redis.pipeline(transaction=False) as pipeline:
        for message in messages:
            pipeline.publish(channel, message.model_dump_json())
        await pipeline.execute()
