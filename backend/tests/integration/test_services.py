import os
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.core.config import Settings
from app.core.resources import Resources
from app.main import create_app

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("TOMATO_RUN_INTEGRATION") != "1",
        reason="set TOMATO_RUN_INTEGRATION=1 with migrated PostgreSQL/PostGIS and Redis",
    ),
]


@pytest.fixture
def expected_migration_heads() -> set[str]:
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    heads = set(ScriptDirectory.from_config(config).get_heads())
    assert heads, "Alembic must define at least one migration head"
    return heads


@pytest.mark.asyncio
async def test_real_readiness_postgis_and_migration(expected_migration_heads: set[str]) -> None:
    app = create_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://tomato.test"
        ) as client:
            response = await client.get("/health/ready")
        assert response.status_code == 200, response.json()
        assert response.json() == {
            "status": "ready",
            "dependencies": {"postgres": "up", "redis": "up"},
        }

        resources = cast(Resources, app.state.resources)
        async with resources.sessions() as session:
            # Exercise an actual geography operation and verify the revision was applied.
            distance = await session.scalar(
                text("SELECT ST_Distance('POINT(0 0)'::geography, 'POINT(0 0)'::geography)")
            )
            revisions = set(await session.scalars(text("SELECT version_num FROM alembic_version")))
        assert distance == 0
        assert revisions == expected_migration_heads


@pytest.mark.asyncio
async def test_real_connection_failure_is_sanitized() -> None:
    missing_database = f"missing_{uuid4().hex}"
    settings = Settings.from_environment().model_copy(update={"postgres_db": missing_database})
    app = create_app(settings)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://tomato.test") as client,
    ):
        response = await client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["error"]["details"] == [{"postgres": "down", "redis": "up"}]
    assert missing_database not in response.text
