from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.db.engine import make_engine


@dataclass(frozen=True)
class Resources:
    engine: AsyncEngine
    sessions: async_sessionmaker[AsyncSession]
    redis: Redis


def make_redis(settings: Settings) -> Redis:
    return Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        password=settings.redis_password.get_secret_value() if settings.redis_password else None,
        socket_connect_timeout=2,
        max_connections=32,
        retry=Retry(NoBackoff(), 0),
    )


@asynccontextmanager
async def open_resources(settings: Settings) -> AsyncIterator[Resources]:
    engine = make_engine(settings, application_name="tomato-api")
    try:
        redis = make_redis(settings)
        try:
            yield Resources(engine, async_sessionmaker(engine, expire_on_commit=False), redis)
        finally:
            await redis.aclose()
    finally:
        await engine.dispose()
