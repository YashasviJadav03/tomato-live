from secrets import token_urlsafe

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from app.core.config import Settings
from app.main import create_app


@pytest.mark.asyncio
async def test_disabled_evaluation_is_hidden_and_returns_404() -> None:
    app = create_app(
        Settings(
            postgres_password=SecretStr(token_urlsafe(24)),
            jwt_secret=SecretStr(token_urlsafe(48)),
            enable_eval_actors=False,
        )
    )
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://tomato.test"
    ) as client:
        result = await client.post("/api/eval/actors", json={"riders": 1})
        schema = (await client.get("/openapi.json")).json()

    assert result.status_code == 404 and result.json()["error"]["code"] == "NOT_FOUND"
    assert "/api/eval/actors" not in schema["paths"]
    assert schema["paths"]["/api/auth/me"]["get"]["security"] == [{"BearerAuth": []}]
    assert schema["components"]["securitySchemes"]["BearerAuth"]["scheme"] == "bearer"


def test_enabled_evaluation_documents_public_contract() -> None:
    app = create_app(
        Settings(
            postgres_password=SecretStr(token_urlsafe(24)),
            jwt_secret=SecretStr(token_urlsafe(48)),
            enable_eval_actors=True,
        )
    )
    schema = app.openapi()
    endpoint = schema["paths"]["/api/eval/actors"]["post"]
    assert endpoint["tags"] == ["Evaluation"]
    assert endpoint.get("security", []) == []
    assert "200" in endpoint["responses"] and "422" in endpoint["responses"]
