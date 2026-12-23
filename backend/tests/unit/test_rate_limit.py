from io import StringIO
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from redis.exceptions import ConnectionError

from app.core import rate_limit
from app.core.config import Settings
from app.core.errors import PublicError
from app.core.logging import application_logger
from app.core.rate_limit import budget_key, enforce, principal_source


def test_source_normalization_and_keys() -> None:
    request = Request(
        {
            "type": "http",
            "client": ("::ffff:192.0.2.1", 123),
            "headers": [(b"x-forwarded-for", b"192.0.2.10")],
        }
    )
    assert principal_source(request) == "192.0.2.1"
    config = Settings.model_validate({"postgres_password": "test"})
    assert "192.0.2.1" not in budget_key(config, "login", "192.0.2.1")
    assert budget_key(config, "login", "same") != budget_key(config, "eval", "same")


@pytest.mark.asyncio
async def test_limiter_failure_policies_and_429(monkeypatch: pytest.MonkeyPatch) -> None:
    app = FastAPI()
    app.state.settings = Settings.model_validate({"postgres_password": "test"})
    app.state.logger = application_logger(StringIO())
    app.state.resources = SimpleNamespace(redis=None)
    request = Request({"type": "http", "app": app, "client": ("192.0.2.3", 10), "headers": []})

    async def outage(*args: object) -> int:
        raise ConnectionError("secret-driver-text")

    monkeypatch.setattr(rate_limit, "consume", outage)
    await enforce(request, "location", actor_id=uuid4())
    await enforce(request, "payment")
    await enforce(request, "support", actor_id=uuid4())
    assert not getattr(request.state, "support_provider_permitted", False)
    for category in ("login", "eval"):
        with pytest.raises(PublicError) as error:
            await enforce(request, category)
        assert error.value.status_code == 503

    async def blocked(*args: object) -> int:
        return 2

    monkeypatch.setattr(rate_limit, "consume", blocked)
    with pytest.raises(PublicError) as error:
        await enforce(request, "location", actor_id=uuid4())
    assert error.value.status_code == 429
    assert cast(dict[str, str], error.value.headers)["Retry-After"] == "2"

    async def allowed(*args: object) -> int:
        return 0

    monkeypatch.setattr(rate_limit, "consume", allowed)
    await enforce(request, "support", actor_id=uuid4())
    assert request.state.support_provider_permitted is True
