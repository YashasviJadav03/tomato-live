import os
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.config import Settings
from app.db.engine import make_engine

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
    pytest.mark.skipif(
        os.environ.get("TOMATO_RUN_INTEGRATION") != "1",
        reason="requires migrated PostgreSQL/PostGIS",
    ),
]


@pytest_asyncio.fixture
async def database() -> AsyncIterator[AsyncConnection]:
    engine = make_engine(Settings.from_environment())
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            try:
                yield connection
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


async def test_normalized_email_is_unique_and_required_for_password_accounts(
    database: AsyncConnection,
) -> None:
    from secrets import token_urlsafe

    from app.auth.passwords import hash_password

    email = f"{uuid4().hex}@example.com"
    hashed = await hash_password(token_urlsafe(24))
    add = text(
        "INSERT INTO actors (id, role, email, password_hash) "
        "VALUES (:id, 'customer', :email, :hash)"
    )
    await database.execute(add, {"id": uuid4(), "email": email, "hash": hashed})
    for invalid in (email, email.upper(), "invalid", None):
        with pytest.raises(IntegrityError):
            async with database.begin_nested():
                await database.execute(add, {"id": uuid4(), "email": invalid, "hash": hashed})


async def test_role_capacity_and_foreign_key_database_constraints(
    database: AsyncConnection,
) -> None:
    rider = uuid4()
    create_actor = text("INSERT INTO actors (id, role, is_evaluation) VALUES (:id, :role, true)")
    create_profile = text("INSERT INTO rider_profiles (actor_id, capacity) VALUES (:id, :capacity)")
    await database.execute(create_actor, {"id": rider, "role": "rider"})
    for role in ("invalid", "admin"):
        with pytest.raises(IntegrityError):
            async with database.begin_nested():
                await database.execute(create_actor, {"id": uuid4(), "role": role})
    for actor_id, capacity in ((rider, 0), (uuid4(), 1)):
        with pytest.raises(IntegrityError):
            async with database.begin_nested():
                await database.execute(create_profile, {"id": actor_id, "capacity": capacity})
    await database.execute(create_profile, {"id": rider, "capacity": 2})
    assert (
        await database.scalar(
            text("SELECT capacity FROM rider_profiles WHERE actor_id = :id"), {"id": rider}
        )
        == 2
    )


async def test_spatial_type_srid_and_gist_index(database: AsyncConnection) -> None:
    typmod = (
        await database.execute(
            text(
                "SELECT postgis_typmod_type(atttypmod), postgis_typmod_srid(atttypmod) "
                "FROM pg_attribute WHERE attrelid = 'restaurant_profiles'::regclass "
                "AND attname = 'pickup_location' AND atttypid = 'geography'::regtype"
            )
        )
    ).one()
    assert typmod == ("Point", 4326)
    index = await database.scalar(
        text(
            "SELECT indexdef FROM pg_indexes WHERE schemaname = current_schema() "
            "AND indexname = 'ix_restaurant_profiles_pickup_gist'"
        )
    )
    assert index is not None and "USING gist (pickup_location)" in index
