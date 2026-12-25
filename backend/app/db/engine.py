from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import Pool

from app.core.config import Settings


def make_engine(
    settings: Settings,
    *,
    poolclass: type[Pool] | None = None,
    worker_connections: int | None = None,
    application_name: str | None = None,
) -> AsyncEngine:
    if worker_connections is not None:
        return create_async_engine(
            settings.database_url(),
            hide_parameters=True,
            pool_pre_ping=True,
            pool_size=worker_connections,
            max_overflow=0,
            pool_timeout=5,
            connect_args={
                "timeout": 5,
                "server_settings": {
                    "application_name": application_name or "tomato-dispatch",
                    "lock_timeout": "2000",
                    "statement_timeout": "5000",
                },
            },
        )
    pool_options = (
        {
            "pool_size": settings.postgres_pool_size,
            "max_overflow": settings.postgres_max_overflow,
            "pool_timeout": settings.postgres_pool_timeout_seconds,
        }
        if poolclass is None
        else {}
    )
    return create_async_engine(
        settings.database_url(),
        hide_parameters=True,
        pool_pre_ping=True,
        poolclass=poolclass,
        connect_args={"server_settings": {"application_name": application_name}}
        if application_name is not None
        else {},
        **pool_options,
    )
