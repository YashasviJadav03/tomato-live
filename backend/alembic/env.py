import asyncio

from alembic.runtime.environment import NameFilterParentNames, NameFilterType
from sqlalchemy.engine import Connection
from sqlalchemy.pool import NullPool

import app.dispatch.models  # noqa: F401 - Register dispatch metadata.
import app.locations.models  # noqa: F401 - Register rider location metadata.
from alembic import context
from app.core.config import Settings
from app.db.engine import make_engine
from app.payments.models import PaymentEvent


def include_name(name: str | None, type_: NameFilterType, parents: NameFilterParentNames) -> bool:
    # PostGIS owns this table. Autogeneration must never propose dropping it.
    return type_ != "table" or name != "spatial_ref_sys"


def run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection, target_metadata=PaymentEvent.metadata, include_name=include_name
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_online() -> None:
    engine = make_engine(Settings.from_environment(), poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(run_migrations)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    context.configure(dialect_name="postgresql", target_metadata=PaymentEvent.metadata)
    with context.begin_transaction():
        context.run_migrations()
else:
    asyncio.run(run_online())
