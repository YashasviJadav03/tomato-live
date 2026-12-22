import asyncio
import logging
import signal

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.logging import application_logger, log_event
from app.core.resources import make_redis
from app.db.engine import make_engine
from app.orders.models import OrderEvent
from app.realtime.notifications import Notification, channel_name, publish


async def publish_batch(
    sessions: async_sessionmaker[AsyncSession], redis: Redis, settings: Settings
) -> int:
    async with sessions.begin() as session:
        events = (
            await session.scalars(
                select(OrderEvent)
                .where(OrderEvent.published_at.is_(None))
                .order_by(OrderEvent.occurred_at, OrderEvent.id)
                .limit(settings.outbox_batch_size)
                .with_for_update(skip_locked=True)
            )
        ).all()
        if events:
            # Hold only outbox-row locks, and bound the entire Redis round trip.
            await publish(
                redis,
                channel_name(settings),
                [
                    Notification(kind="order", entity_id=row.order_id, revision=row.version)
                    for row in events
                ],
                settings.realtime_publish_timeout_seconds,
            )
            now = await session.scalar(select(func.clock_timestamp()))
            for row in events:
                row.published_at = now
    return len(events)


async def publisher_loop(
    sessions: async_sessionmaker[AsyncSession],
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    logger: logging.Logger,
) -> None:
    delay = settings.outbox_idle_seconds
    while not stop.is_set():
        try:
            count = await publish_batch(sessions, redis, settings)
            delay = settings.outbox_idle_seconds
            if count:
                continue
        except (RedisError, TimeoutError, SQLAlchemyError) as exc:
            log_event(logger, logging.WARNING, "outbox_publish_retry", failure=type(exc).__name__)
            delay = min(delay * 2, 10)
        try:
            await asyncio.wait_for(stop.wait(), delay)
        except TimeoutError:
            continue


async def main() -> None:
    settings = Settings.from_environment()
    logger = application_logger()
    engine = make_engine(settings, worker_connections=1, application_name="tomato-outbox")
    redis = make_redis(settings)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()

    def shutdown(signum: int, frame: object) -> None:
        loop.call_soon_threadsafe(stop.set)

    handlers = {sig: signal.signal(sig, shutdown) for sig in (signal.SIGINT, signal.SIGTERM)}
    log_event(logger, logging.INFO, "outbox_publisher_started")
    try:
        await publisher_loop(async_sessionmaker(engine), redis, settings, stop, logger)
    finally:
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
        try:
            await redis.aclose()
        finally:
            await engine.dispose()
        log_event(logger, logging.INFO, "outbox_publisher_stopped")


if __name__ == "__main__":
    asyncio.run(main())
