import json
from collections.abc import AsyncIterator
from io import StringIO
from secrets import token_urlsafe
from uuid import UUID

import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel, SecretStr

from app.core.config import Settings
from app.core.logging import application_logger
from app.main import create_app

pytestmark = pytest.mark.asyncio


class ValidationBody(BaseModel):
    count: int


@pytest.fixture
def log_stream() -> StringIO:
    return StringIO()


@pytest.fixture
def app(log_stream: StringIO) -> FastAPI:
    application = create_app(
        Settings(
            postgres_password=SecretStr("unit-test-value"),
            jwt_secret=SecretStr(token_urlsafe(48)),
            cors_origins=("http://localhost:5173",),
        ),
        logger=application_logger(log_stream),
    )

    @application.post("/test/validation")
    async def validate(body: ValidationBody) -> ValidationBody:
        return body

    @application.get("/test/exception")
    async def exception() -> None:
        raise RuntimeError("sensitive-driver-details")

    @application.get("/test/unauthorized")
    async def unauthorized() -> None:
        raise HTTPException(
            status_code=401,
            detail="sensitive-auth-details",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return application


@pytest_asyncio.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://tomato.test") as test_client,
    ):
        yield test_client


async def test_construction_and_lifespan(app: FastAPI) -> None:
    assert not hasattr(app.state, "resources")
    async with app.router.lifespan_context(app):
        assert app.state.resources.sessions is not None
    assert not hasattr(app.state, "resources")


async def test_docs_and_openapi(client: AsyncClient) -> None:
    docs = await client.get("/docs")
    schema = await client.get("/openapi.json")

    assert docs.status_code == 200
    assert "Swagger UI" in docs.text
    assert schema.status_code == 200
    assert schema.json()["info"]["title"] == "Tomato Live"
    assert "/health/live" in schema.json()["paths"]


async def test_liveness_does_not_require_lifespan(app: FastAPI) -> None:
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://tomato.test"
    ) as client:
        response = await client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "alive"}
    assert response.headers["X-Tomato-Revision"] == "development"


async def test_generated_and_propagated_request_ids(client: AsyncClient) -> None:
    generated = (await client.get("/health/live")).headers["X-Request-ID"]
    malformed = await client.get("/health/live", headers={"X-Request-ID": "invalid id"})
    supplied = await client.get("/unknown", headers={"X-Request-ID": "client.ID-123"})

    assert UUID(generated).version == 4
    assert UUID(malformed.headers["X-Request-ID"]).version == 4
    assert supplied.headers["X-Request-ID"] == "client.ID-123"
    assert supplied.status_code == 404
    assert supplied.json() == {
        "error": {
            "code": "NOT_FOUND",
            "message": "Not Found",
            "details": [],
            "request_id": "client.ID-123",
        }
    }


async def test_validation_error_normalizes_and_redacts(client: AsyncClient) -> None:
    response = await client.post(
        "/test/validation",
        json={"count": "sensitive-submission"},
        headers={"X-Request-ID": "validation-test"},
    )

    assert response.status_code == 422
    assert "sensitive-submission" not in response.text
    assert response.json() == {
        "error": {
            "code": "VALIDATION_ERROR",
            "message": "Request validation failed",
            "details": [{"source": "body", "type": "int_parsing"}],
            "request_id": "validation-test",
        }
    }


async def test_internal_failure_is_sanitized(client: AsyncClient, log_stream: StringIO) -> None:
    response = await client.get(
        "/test/exception?token=sensitive-query",
        headers={
            "X-Request-ID": "internal-test",
            "Authorization": "Bearer sensitive-auth-header",
            "Origin": "http://localhost:5173",
        },
    )

    assert response.status_code == 500
    assert response.headers["Access-Control-Allow-Origin"] == "http://localhost:5173"
    assert response.json() == {
        "error": {
            "code": "INTERNAL_ERROR",
            "message": "Internal server error",
            "details": [],
            "request_id": "internal-test",
        }
    }
    logs = log_stream.getvalue()
    assert "sensitive-" not in logs
    events = [json.loads(line) for line in logs.splitlines()]
    request_events = [
        event for event in events if event["event"] in {"request_failed", "response_started"}
    ]
    assert [(event["event"], event["request_id"]) for event in request_events] == [
        ("request_failed", "internal-test"),
        ("response_started", "internal-test"),
    ]


async def test_http_error_preserves_auth_challenge(client: AsyncClient) -> None:
    response = await client.get("/test/unauthorized")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHORIZED"
    assert "sensitive-auth-details" not in response.text
    assert response.headers["WWW-Authenticate"] == "Bearer"


async def test_cors_rejects_unlisted_origin(client: AsyncClient) -> None:
    preflight = await client.options(
        "/health/live",
        headers={
            "Origin": "http://unlisted.example.test",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert preflight.status_code == 400
    assert "Access-Control-Allow-Origin" not in preflight.headers
