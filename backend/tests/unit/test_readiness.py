import asyncio
from collections.abc import AsyncIterator
from secrets import token_urlsafe

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from redis.exceptions import ConnectionError

from app.api import health
from app.core.config import Settings
from app.core.resources import Resources
from app.main import create_app

pytestmark = pytest.mark.asyncio


async def available(resources: Resources) -> None:
    pass


async def unavailable(resources: Resources) -> None:
    raise ConnectionError("sensitive-redis-error")


async def stalled(resources: Resources) -> None:
    await asyncio.Event().wait()


@pytest_asyncio.fixture
async def client(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[AsyncClient]:
    monkeypatch.setattr(health, "check_postgres", available)
    monkeypatch.setattr(health, "check_redis", available)
    app = create_app(
        Settings(
            postgres_password=SecretStr("unit-test-value"),
            jwt_secret=SecretStr(token_urlsafe(48)),
            readiness_timeout_seconds=0.02,
        )
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://tomato.test") as test_client,
    ):
        yield test_client


async def test_ready_when_dependencies_are_available(client: AsyncClient) -> None:
    response = await client.get("/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "dependencies": {"postgres": "up", "redis": "up"}}


async def test_unready_when_redis_fails(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(health, "check_redis", unavailable)
    response = await client.get("/health/ready")

    assert response.status_code == 503
    assert "sensitive-redis-error" not in response.text
    assert response.json() == {
        "error": {
            "code": "DEPENDENCIES_UNAVAILABLE",
            "message": "Required dependencies are unavailable",
            "details": [{"postgres": "up", "redis": "down"}],
            "request_id": response.headers["X-Request-ID"],
        }
    }


async def test_stalled_probe_times_out(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(health, "check_postgres", stalled)
    response = await client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["error"]["details"] == [{"postgres": "timeout", "redis": "up"}]
