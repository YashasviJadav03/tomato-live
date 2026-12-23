import asyncio
import os

import pytest

from app.core.config import Settings
from app.core.rate_limit import budget_key, consume
from app.core.resources import make_redis

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
    pytest.mark.skipif(os.environ.get("TOMATO_RUN_INTEGRATION") != "1", reason="requires Redis"),
]


async def test_atomic_shared_token_bucket_refill_and_expiry() -> None:
    settings = Settings.from_environment().model_copy(
        update={
            "rate_limit_location": 5,
            "rate_limit_window_seconds": 2,
            "rate_limit_timeout_seconds": 1,
        }
    )
    a, b = make_redis(settings), make_redis(settings)
    principal = "actor:example"
    key = budget_key(settings, "location", principal)
    try:
        replies = await asyncio.gather(
            *(consume(a if i % 2 else b, settings, "location", principal) for i in range(20))
        )
        assert sum(reply == 0 for reply in replies) == 5
        assert all(reply >= 0 for reply in replies)
        assert await consume(a, settings, "location", "actor:other") == 0
        assert await consume(b, settings, "offers", principal) == 0
        assert 0 < await a.pttl(key) <= 2000
        await asyncio.sleep(0.5)
        assert await consume(a, settings, "location", principal) == 0
        await asyncio.sleep(2.1)
        assert not await b.exists(key)
    finally:
        await a.aclose()
        await b.aclose()
