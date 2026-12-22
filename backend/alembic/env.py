import asyncio

from alembic.runtime.environment import NameFilterParentNames, NameFilterType
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.pool import NullPool

import app.dispatch.models  # noqa: F401 - Register dispatch metadata.
import app.locations.models  # noqa: F401 - Register rider location metadata.
from alembic import context
from app.core.config import Settings
from app.db.engine import make_engine
from app.payments.models import PaymentEvent


def run_migrations(connection: Connection) -> None:
    # Keep the catalog read and Alembic operations inside an explicitly committed transaction.
    with connection.begin():
        extension_tables: set[str] = set(
            connection.execute(
                text(
                    "SELECT relation.relname FROM pg_catalog.pg_depend AS dependency "
                    "JOIN pg_catalog.pg_class AS relation ON relation.oid = dependency.objid "
                    "WHERE dependency.classid = 'pg_catalog.pg_class'::regclass "
                    "AND dependency.refclassid = 'pg_catalog.pg_extension'::regclass "
                    "AND dependency.deptype = 'e' AND relation.relkind IN ('r', 'p', 'f') "
                    "AND pg_catalog.pg_table_is_visible(relation.oid)"
                )
            ).scalars()
        )

        def include_name(
            name: str | None, type_: NameFilterType, parents: NameFilterParentNames
        ) -> bool:
            # The extension manages its own tables. Unmodeled application tables still report drift.
            return type_ != "table" or name not in extension_tables

        context.configure(
            connection=connection, target_metadata=PaymentEvent.metadata, include_name=include_name
        )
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
