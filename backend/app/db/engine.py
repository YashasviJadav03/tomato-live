from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import Pool

from app.core.config import Settings


def make_engine(settings: Settings, *, poolclass: type[Pool] | None = None) -> AsyncEngine:
    return create_async_engine(
        settings.database_url(), hide_parameters=True, pool_pre_ping=True, poolclass=poolclass
    )
