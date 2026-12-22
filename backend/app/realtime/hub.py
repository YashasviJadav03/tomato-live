import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from uuid import UUID

from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings
from app.core.errors import PublicError
from app.core.logging import log_event
from app.realtime.notifications import Notification, channel_name, publish


@dataclass(eq=False, slots=True)
class Subscription:
    order_id: UUID
    rider_id: UUID | None = None
    wake: asyncio.Event = field(default_factory=asyncio.Event)


class Hub:
    """One subscriber socket per API process with one wake flag per open stream."""

    def __init__(self, redis: Redis, settings: Settings, logger: logging.Logger) -> None:
        self.redis = redis
        self.channel = channel_name(settings)
        self.publish_timeout = settings.realtime_publish_timeout_seconds
        self.capacity = settings.tracking_max_streams
        self.read_slots = asyncio.Semaphore(settings.tracking_read_concurrency)
        self.logger = logger
        self.orders: dict[UUID, set[Subscription]] = {}
        self.riders: dict[UUID, set[Subscription]] = {}
        self.active_count = 0
        self.listening = asyncio.Event()

    def register(self, order_id: UUID) -> Subscription:
        if self.active_count >= self.capacity:
            raise PublicError(503, "TRACKING_CAPACITY", "Tracking is temporarily at capacity")
        stream = Subscription(order_id)
        self.orders.setdefault(order_id, set()).add(stream)
        self.active_count += 1
        return stream

    def bind_rider(self, stream: Subscription, rider_id: UUID | None) -> None:
        if rider_id == stream.rider_id:
            return
        if stream.rider_id is not None:
            related = self.riders[stream.rider_id]
            related.remove(stream)
            if not related:
                del self.riders[stream.rider_id]
        stream.rider_id = rider_id
        if rider_id is not None:
            self.riders.setdefault(rider_id, set()).add(stream)

    def unregister(self, stream: Subscription) -> None:
        self.bind_rider(stream, None)
        related = self.orders[stream.order_id]
        related.remove(stream)
        if not related:
            del self.orders[stream.order_id]
        self.active_count -= 1

    def notify(self, message: Notification) -> None:
        subscribers = self.orders if message.kind == "order" else self.riders
        for stream in subscribers.get(message.entity_id, ()):
            stream.wake.set()

    async def publish_location(self, rider_id: UUID, revision: int) -> None:
        try:
            await publish(
                self.redis,
                self.channel,
                [Notification(kind="rider", entity_id=rider_id, revision=revision)],
                self.publish_timeout,
            )
        except (RedisError, TimeoutError) as exc:
            log_event(
                self.logger,
                logging.WARNING,
                "location_notification_failed",
                failure=type(exc).__name__,
            )

    async def listen(self) -> None:
        delay = 0.25
        while True:
            try:
                async with self.redis.pubsub() as subscriber:
                    async with asyncio.timeout(2):
                        await subscriber.subscribe(self.channel)
                    async for message in subscriber.listen():
                        if message["type"] == "subscribe":
                            delay = 0.25
                            self.listening.set()
                            # Read committed state again after a new subscription.
                            for streams in self.orders.values():
                                for stream in streams:
                                    stream.wake.set()
                        elif message["type"] == "message":
                            try:
                                notification = Notification.model_validate_json(message["data"])
                            except ValidationError:
                                continue
                            self.notify(notification)
            except (RedisError, TimeoutError) as exc:
                self.listening.clear()
                log_event(
                    self.logger,
                    logging.WARNING,
                    "tracking_subscriber_retry",
                    failure=type(exc).__name__,
                )
                await asyncio.sleep(delay)
                delay = min(delay * 2, 5)

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        task = asyncio.create_task(self.listen())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
