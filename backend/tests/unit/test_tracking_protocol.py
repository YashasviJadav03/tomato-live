import asyncio
from collections.abc import AsyncGenerator
from time import time
from uuid import uuid4

import pytest
from starlette.types import Message

from app.core.config import Settings
from app.core.errors import PublicError
from app.core.logging import application_logger
from app.core.resources import make_redis
from app.realtime.hub import Hub
from app.realtime.notifications import Notification
from app.tracking.router import TrackingResponse


@pytest.mark.asyncio
async def test_coalesced_wakes_and_slow_send_do_not_block_other_streams() -> None:
    settings = Settings.model_validate({"postgres_password": "test", "tracking_max_streams": 2})
    redis = make_redis(settings)
    try:
        hub = Hub(redis, settings, application_logger())
        first = hub.register(uuid4())
        second = hub.register(uuid4())
        with pytest.raises(PublicError, match="TRACKING_CAPACITY"):
            hub.register(uuid4())
        rider = uuid4()
        hub.bind_rider(first, rider)
        for revision in range(1, 1001):
            hub.notify(Notification(kind="rider", entity_id=rider, revision=revision))
        assert first.wake.is_set() and not second.wake.is_set()
        first.wake.clear()
        assert not first.wake.is_set()

        blocked = asyncio.Event()
        slow_entered = asyncio.Event()
        delivered: list[bytes] = []

        async def body() -> AsyncGenerator[bytes, None]:
            yield b": heartbeat\n\n"

        async def slow(message: Message) -> None:
            if message.get("body"):
                slow_entered.set()
                await blocked.wait()

        async def fast(message: Message) -> None:
            if message.get("body"):
                delivered.append(message["body"])

        async def unused_receive() -> Message:
            raise AssertionError("ASGI 2.4 uses write-side disconnect detection")

        scope = {"type": "http", "asgi": {"spec_version": "2.4"}}
        expires = int(time()) + 5
        slow_stream = TrackingResponse(body(), hub, first, 0.25, expires)
        fast_stream = TrackingResponse(body(), hub, second, 0.25, expires)
        async with asyncio.TaskGroup() as group:
            stalled = group.create_task(slow_stream(scope, unused_receive, slow))
            await asyncio.wait_for(slow_entered.wait(), 1)
            await fast_stream(scope, unused_receive, fast)
            assert not stalled.done()
            assert delivered == [b": heartbeat\n\n"]
        assert hub.active_count == 0 and not hub.orders and not hub.riders
    finally:
        await redis.aclose()
